"""PreToolUse 훅: 도구가 실행되기 전에 보고 막는다.

막는 것
1. 비밀번호 파일(.env, reader.env, *.env, pgpass.conf, %APPDATA%\\postgresql, secrets/ 아래 전부)을
   Read·Edit·Write·Grep 로 열거나, 셸 명령(Bash·PowerShell)에 이름이 나오는 것
2. podcast DB 구조 변경: psql·docker exec·python 등으로 ALTER/CREATE/DROP/TRUNCATE
   (dropdb·createdb·pg_restore 포함)를 podcast DB 에 보내는 것. 시험 DB(podcast_test*)는 허용
3. migrate_*.py 실행. --db podcast_test* 로 시험 DB 를 가리킬 때만 허용
4. ssh·scp 서버 접속(PowerShell 포함), docker compose down -v
5. 파일 고치기(Edit·MultiEdit·Write·NotebookEdit)가 지금 작업 폴더(CLAUDE_PROJECT_DIR, worktree) 밖을 향하는 것.
   다른 worktree·원래 폴더를 고치지 못하게. 예외: 임시 폴더(scratchpad)와 ~/.claude/projects(기억 파일)

막으면 Claude 에게 이유를, 진우 화면에 systemMessage 를, harness.log 에 한 줄을 남긴다.
이 스크립트가 오류로 죽어도 막는다(fail-closed).
"""

import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness_common as hc  # noqa: E402

# ---- 1. 비밀번호 파일 -------------------------------------------------------
# (?<![\w.]) 로 .venv·os.environ 같은 것은 빼고, .env / reader.env / x.env / .env.local 을 잡는다
SECRET_RE = re.compile(
    r"(?i)(?<![\w.])[\w-]*\.env(?:\.[\w-]+)?(?![\w-])"   # .env, reader.env, .env.local
    r"|pgpass"                                            # pgpass.conf, .pgpass, PGPASSFILE
    r"|roaming[\\/]+postgresql|appdata%?[\\/]+postgresql"  # %APPDATA%\postgresql 폴더
    r"|\.en[*?\[]|\*\.env|\.e\*"                          # 와일드카드로 우회: .en? .e* *.env
    r"|(?<![\w-])secrets(?:[\\/]|$)"                      # secrets/ 폴더(anthropic.env, db_passwords 등)
)
PATH_KEYS = ("file_path", "path", "notebook_path", "glob")
FILE_TOOLS = {"Read", "Edit", "MultiEdit", "Write", "NotebookEdit", "NotebookRead", "Grep"}
SHELL_TOOLS = {"Bash", "PowerShell"}


def secret_hit(text):
    m = SECRET_RE.search(text or "")
    return m.group(0) if m else None


def check_secret(tool, tool_input):
    if tool in FILE_TOOLS:
        for key in PATH_KEYS:
            hit = secret_hit(str(tool_input.get(key) or ""))
            if hit:
                return f"비밀번호 파일({hit})은 열지 않는다 (CLAUDE.md '하지 말 것')"
    if tool in SHELL_TOOLS:
        hit = secret_hit(tool_input.get("command", ""))
        if hit:
            return (f"셸 명령에 비밀번호 파일({hit})이 나온다. cat·type·Get-Content 등 어떤 방법으로도 "
                    "읽거나 옮기지 않는다 (CLAUDE.md '하지 말 것')")
    return None


# ---- 2·3. podcast DB 구조 변경, migrate_*.py ---------------------------------
PROTECTED_DB = "podcast"
TEST_DB_RE = re.compile(r"podcast_test(?:_[a-z0-9_]+)?")
DDL_RE = re.compile(r"(?i)\b(alter|create|drop|truncate|dropdb|createdb|pg_restore)\b")
PYTHON_RE = re.compile(r"(?i)\bpython[\w.]*\b|(?<![\w.])py(?:\.exe)?(?=\s)")                # python, py 런처
EXEC_RE = re.compile(r"(?i)\b(psql|pg_restore|dropdb|createdb|docker\s+(?:compose\s+)?exec)\b|" + PYTHON_RE.pattern[4:])
MIGRATE_RE = re.compile(r"(?i)\bmigrate_\w+")
TARGET_RES = [
    re.compile(r"(?<![\w-])(?:-d|--dbname)(?:\s+|=)?['\"]?([\w-]+)"),        # psql -d x, --dbname=x
    re.compile(r"(?i)\bdbname\s*=\s*['\"]?(\w+)"),                            # "dbname=x ..."
    re.compile(r"(?i)postgres(?:ql)?://[^\s'\"/]*/(\w+)"),                    # URI .../x
    re.compile(r"(?i)\bconnect\(\s*(?:dbname\s*=\s*)?['\"](\w+)['\"]"),      # mixdb.connect('x')
    re.compile(r"--db['\"]?\s*[,=\s]\s*['\"]?(\w+)"),                         # --db x, '--db','x'
    re.compile(r"(?i)\b(?:create|drop|alter)\s+database\s+(?:if\s+(?:not\s+)?exists\s+)?\"?(\w+)"),
    re.compile(r"\\c(?:onnect)?\s+(\w+)"),                                    # psql 안의 \c x
]
DEFAULT_CONNECT_RE = re.compile(r"(?i)\bconnect\(\s*\)")                     # mixdb.connect() 기본값 podcast
ADMIN_DB_RE = re.compile(r"(?i)\b(dropdb|createdb)\b([^;&|\n]*)")
# git 커밋 글에는 무슨 낱말이든 나올 수 있으니 DB 검사에서는 뺀다
GIT_MSG_RE = re.compile(r"(?s)\bgit\s+commit\b.*?(?:<<-?\s*'?(\w+)'?.*?\n\1\b|-m\s*(\"(?:[^\"\\]|\\.)*\"|'[^']*'))")
SQL_FILE_RE = re.compile(r"""(?i)(?:-f\s*|--file[=\s]|<\s*|Get-Content\s+)['"]?([^\s'"|;&]+\.sql)""")


def strip_git_messages(cmd):
    return GIT_MSG_RE.sub("git commit <글>", cmd)


def sql_file_text(cmd, cwd):
    """명령이 넘기는 .sql 파일도 읽어서 함께 본다(psql -f x.sql, < x.sql)."""
    out = []
    for name in SQL_FILE_RE.findall(cmd):
        p = Path(name)
        if not p.is_absolute():
            p = Path(cwd or hc.ROOT) / p
        try:
            out.append(p.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
    return "\n".join(out)


def db_targets(text):
    found = set()
    for pat in TARGET_RES:
        found.update(m.lower() for m in pat.findall(text))
    for _, args in ADMIN_DB_RE.findall(text):
        words = [w for w in args.split() if not w.startswith("-")]
        if words:
            found.add(words[-1].strip("'\"").lower())
    if DEFAULT_CONNECT_RE.search(text):
        found.add(PROTECTED_DB)
    found.discard("podcast-dev-db")   # 컨테이너 이름
    return found


def is_test_db(name):
    return bool(TEST_DB_RE.fullmatch(name))


def check_db(cmd, cwd=None):
    text = strip_git_messages(cmd)
    text = text + "\n" + sql_file_text(text, cwd)
    if not EXEC_RE.search(text):
        return None
    targets = db_targets(text)
    only_test = bool(targets) and all(is_test_db(t) for t in targets)
    if MIGRATE_RE.search(text) and PYTHON_RE.search(text) and not only_test:
        return ("migrate_*.py 는 podcast DB 구조를 바꾼다. 진우가 직접 실행한다. "
                "시험은 --db podcast_test_... 로 시험 DB 에서만")
    m = DDL_RE.search(text)
    if m and (not targets or PROTECTED_DB in targets):
        where = "podcast" if targets else "대상 DB 를 알 수 없음(psql 기본값은 podcast)"
        return (f"podcast DB 구조 변경({m.group(1).upper()}, {where})은 진우가 직접 실행한다. "
                "시험 DB(podcast_test*)에서는 -d podcast_test_... 로 대상을 밝히면 된다")
    return None


# ---- 4. 그 밖의 '하지 말 것': 서버 접속(ssh·scp), docker compose down -v -------
# settings.json 의 Bash(ssh:*) 거부는 Bash 도구에만 걸리고 PowerShell·명령 중간의 ssh 는 못 본다
SSH_RE = re.compile(r"(?im)(?:^|[;&|(`{])\s*(?:sudo\s+|&\s*)?['\"]?(?:[\w:\\/.-]*[\\/])?(ssh|scp)(?:\.exe)?['\"]?(?=\s|$)")  # 명령 자리의 ssh
DOWN_V_RE = re.compile(r"(?i)\bdocker[\s-]+compose\b[^;&|\n]*\bdown\b[^;&|\n]*(?:\s-v\b|--volumes)")


def check_other(cmd):
    text = strip_git_messages(cmd)
    if SSH_RE.search(text):
        return "서버", "실제 서버에 ssh·scp 로 접속하지 않는다. 서버 쪽은 가짜로 시험하고 실제 실행은 진우가 한다"
    if DOWN_V_RE.search(text):
        return "DB구조", "docker compose down -v 는 DB 데이터를 지운다. 하지 않는다"
    return None, None


# ---- 5. 작업 폴더 밖 고치기 ----------------------------------------------------
EDIT_TOOLS = {"Edit", "MultiEdit", "Write", "NotebookEdit"}


def _norm(path):
    return os.path.normcase(os.path.abspath(os.path.expandvars(os.path.expanduser(str(path)))))


def _inside(path, folder):
    path, folder = _norm(path), _norm(folder)
    return path == folder or path.startswith(folder.rstrip("\\/") + os.sep)


def allowed_write_dirs():
    """작업 폴더 밖이어도 써도 되는 곳: 임시 폴더, Claude 기억 폴더. HARNESS_EXTRA_WRITE_DIRS(; 구분)로 더할 수 있다."""
    dirs = [tempfile.gettempdir(), Path.home() / ".claude" / "projects"]
    dirs += [d for d in os.environ.get("HARNESS_EXTRA_WRITE_DIRS", "").split(";") if d.strip()]
    return dirs


def check_outside(tool, tool_input, cwd=None):
    if tool not in EDIT_TOOLS:
        return None
    raw = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "").strip()
    if not raw:
        return None
    path = Path(raw)
    if not path.is_absolute():
        path = Path(cwd or hc.ROOT) / path
    if _inside(path, hc.ROOT) or any(_inside(path, d) for d in allowed_write_dirs()):
        return None
    return (f"작업 폴더 {hc.ROOT} 밖의 파일({path})은 고치지 않는다. 다른 worktree·원래 폴더는 그 창(그 역할)의 몫이다. "
            "필요하면 멈추고 진우에게 보고한다 (PARALLEL.md 공통 규칙 1·2)")


# ---- 판정 -------------------------------------------------------------------
def decide(event):
    tool = event.get("tool_name", "")
    tool_input = event.get("tool_input") or {}
    reason = check_secret(tool, tool_input)
    kind = "비밀파일"
    if not reason and tool in SHELL_TOOLS:
        reason = check_db(tool_input.get("command", ""), event.get("cwd"))
        kind = "DB구조"
    if not reason and tool in SHELL_TOOLS:
        kind, reason = check_other(tool_input.get("command", ""))
    if not reason and tool in EDIT_TOOLS:
        kind, reason = "폴더밖", check_outside(tool, tool_input, event.get("cwd"))
    if not reason:
        return None
    what = tool_input.get("command") or tool_input.get("file_path") or tool_input.get("path") or ""
    return kind, reason, what


def deny(kind, tool, reason, what):
    hc.log("막음", kind, tool, reason, what)
    hc.emit({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": f"[하네스] {reason}",
        },
        "systemMessage": f"[하네스] 막음({kind}, {tool}): {reason}",
    })


def main():
    try:
        event = hc.read_input()
        result = decide(event)
        if result:
            kind, reason, what = result
            deny(kind, event.get("tool_name", "?"), reason, what)
    except Exception as e:  # noqa: BLE001  오류면 막는다
        hc.log("막음", "훅오류", type(e).__name__)
        sys.stderr.write(f"[하네스] guard.py 오류로 막음: {type(e).__name__}: {e}\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
