"""PreToolUse 훅: 도구가 실행되기 전에 보고 막는다.

원칙: 위험한 글자가 "여는 파일"이나 "실행하는 것" 자리에 있을 때만 막는다. 명령을 쪼개 보지 못하거나
(따옴표가 안 닫힘 등) 자리를 판단할 수 없으면 글자만 보고 막는다(예전 방식).
셸 명령은 낱말로 쪼갠 뒤 "데이터 자리"만 지우고(가리고) 나머지를 글자 검사한다. 데이터 자리:
  grep·rg·git grep·Select-String 의 찾을 무늬, git commit 의 글(-m, -F - 의 heredoc), echo·printf 의 인자,
  데이터로만 쓰는 명령(cat·git 등)에 넘기는 heredoc 본문. 단 뒤에 python·psql·xargs 처럼 받은 것을 실행할 수 있는
  명령이 파이프로 이어지면 가리지 않는다. $(...)·`...` 속은 가리지 않고 따로 쪼개 본다.
  python 코드(-c, heredoc)는 비밀 파일 검사에서는 가리지 않고, DB 검사에서만 DB 접속·실행 흔적이 없으면 가린다.

막는 것
1. 비밀번호 파일(.env, reader.env, *.env, pgpass.conf, %APPDATA%\\postgresql, secrets/ 아래 전부)을
   Read·Edit·Write·Grep 로 열거나, 셸 명령의 데이터 자리가 아닌 곳에 이름이 나오는 것
   + 비밀 파일이 든 폴더를 통째로 읽기: grep -r(포함 무늬로 비밀 파일을 뺀 것은 허용, git grep 허용),
     rg --hidden·--no-ignore, find -exec 읽기, xargs 읽기, 목록 | Get-Content·Select-String·ForEach-Object,
     읽기 명령에 $(...)·반복 변수($_, for·read 변수)·비밀 파일에 맞는 와일드카드, cp -r·tar·zip 으로 그 폴더
   + 컨테이너 환경 변수 보기: docker inspect(--format 이 상태만 볼 때 허용), docker exec·compose exec·run 의
     env·printenv·sh -c '$VAR', docker compose config(--quiet 허용), powershell -EncodedCommand
2. podcast DB 구조 변경: psql·docker exec·python 등으로 ALTER/CREATE/DROP/TRUNCATE
   (dropdb·createdb·pg_restore 포함)를 podcast DB 에 보내는 것. 시험 DB(podcast_test*)는 허용
3. migrate_*.py 실행. --db podcast_test* 로 시험 DB 를 가리킬 때만 허용
4. ssh·scp 서버 접속(PowerShell 포함), docker compose down -v, docker volume rm·prune,
   docker system prune --volumes (DB 데이터 삭제)
5. 파일 고치기(Edit·MultiEdit·Write·NotebookEdit)가 지금 작업 폴더(CLAUDE_PROJECT_DIR, worktree) 밖을 향하는 것.
   다른 worktree·원래 폴더를 고치지 못하게. 예외: 임시 폴더(scratchpad)와 ~/.claude/projects(기억 파일)

막으면 Claude 에게 이유를, 진우 화면에 systemMessage 를, harness.log 에 한 줄을 남긴다.
이 스크립트가 오류로 죽어도 막는다(fail-closed): 안에서 난 오류는 종료 코드 2, 문법·import 오류로 아예 못 뜨면
settings.json 명령 끝의 `|| exit 2` 가 2 로 바꾼다(Claude Code 는 종료 코드 2 만 막음으로 본다. 1 이면 그냥 실행).

한계 (글자 검사로는 못 막는다. 막는 척하지 않는다)
- 글자 쪼개기: 변수로 이어 붙이기(x=.e; cat ${x}nv), base64·printf '\\x2e' 로 만들기, 환경 변수에 든 경로
- 임시 스크립트 우회: 파일에 코드를 써 두고(Write) 나중에 python x.py 로 실행하면 그 파일 속은 보지 않는다
  (.sql 파일만 읽어 본다)
- 프로그램 안에서 여는 것: 프로그램이 스스로 .env 를 읽거나 DB 를 바꾸는 것(예: 다른 이름의 모듈)
- 그래서 이 가드는 실수 막기용이다. 비밀 값은 애초에 이 PC 의 작업 폴더에 두지 않는 것이 진짜 방어다
"""

import fnmatch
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
# 폴더 안 파일 이름 하나가 비밀 파일인지 (폴더 통째 읽기·와일드카드 검사용)
SECRET_NAME_RE = re.compile(r"(?i)^(?:[\w-]*\.env(?:\.[\w-]+)?|\.?pgpass(?:\.conf)?|secrets|db_passwords)$")
SECRET_SAMPLES = (".env", "reader.env", "anthropic.env", "x.env", ".env.local", "db_passwords", "pgpass.conf",
                  ".pgpass")
PATH_KEYS = ("file_path", "path", "notebook_path", "glob")
FILE_TOOLS = {"Read", "Edit", "MultiEdit", "Write", "NotebookEdit", "NotebookRead", "Grep"}
SHELL_TOOLS = {"Bash", "PowerShell"}


def secret_hit(text):
    m = SECRET_RE.search(text or "")
    return m.group(0) if m else None


# ---- 셸 명령 쪼개기 ------------------------------------------------------------

class ParseError(Exception):
    pass


class Word:
    """낱말 하나. start·end 는 원문 위치, value 는 따옴표만 뺀 글(역슬래시는 그대로 — Windows 경로).
    subs: [(안쪽 시작, 안쪽 끝, 쪼갠 명령들)] — $(...)·`...`·PowerShell (...). unsafe: 쪼개지 못한 펼침이 있음."""

    __slots__ = ("start", "end", "value", "subs", "unsafe", "quoted")

    def __init__(self, start, end, value, subs, unsafe=False, quoted=False):
        self.start, self.end, self.value, self.subs, self.unsafe, self.quoted = start, end, value, subs, unsafe, quoted


class Heredoc:
    __slots__ = ("start", "end", "quoted")

    def __init__(self, start, end, quoted):
        self.start, self.end, self.quoted = start, end, quoted


class Cmd:
    def __init__(self):
        self.words, self.redirs, self.heredocs, self.herestrings, self.sep = [], [], [], [], None


REDIR_RE = re.compile(r"(?:\d+|&|\*)?(?:<<<|<<-|<<|&>>|>>|>\||>&|<&|&>|>|<)")
MAX_DEPTH = 30


class Parser:
    def __init__(self, s, ps):
        self.s, self.ps, self.esc, self.stops, self.depth = s, ps, "`" if ps else "\\", [], 0

    # 명령 목록. stop 글자(')' 또는 '`')를 만나면 거기서 멈추고 (명령들, 그 다음 위치)
    def parse(self, i=0, stop=None):
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise ParseError("너무 깊음")
        s, n = self.s, len(self.s)
        cmds, pending = [], []
        cur = [Cmd()]
        self.stops.append(stop)

        def end(sep):
            c = cur[0]
            if c.words or c.redirs or c.heredocs or c.herestrings:
                c.sep = sep
                cmds.append(c)
            cur[0] = Cmd()

        try:
            while i < n:
                c = s[i]
                if c in " \t\r":
                    i += 1
                    continue
                if s.startswith(self.esc + "\n", i) or s.startswith(self.esc + "\r\n", i):
                    i += 2 if s[i + 1] == "\n" else 3
                    continue
                if c == "\n":
                    end("\n")
                    i += 1
                    if pending:
                        i = self.read_heredocs(i, pending)
                        pending = []
                    continue
                if stop and c == stop:
                    end(None)
                    if pending:
                        raise ParseError("heredoc 이 안 끝남")
                    return cmds, i + 1
                if c == "#":
                    j = s.find("\n", i)
                    i = n if j < 0 else j
                    continue
                two = s[i:i + 2]
                if two in ("&&", "||"):
                    end(two)
                    i += 2
                    continue
                if two == "|&" and not self.ps:
                    end("|")
                    i += 2
                    continue
                if c in "|;":
                    end(c)
                    i += 1
                    continue
                m = REDIR_RE.match(s, i)
                if m and not (c == "&" and m.group(0) == "&"):
                    i = self.redirect(m, cur[0], pending)
                    continue
                if c == "&":
                    if not self.ps:
                        end("&")
                    i += 1          # PowerShell: & 는 부르기 연산자
                    continue
                if c in "(){}":
                    if c == "{" and s[i + 1:i + 2] == "}":
                        pass                                    # find -exec ... {} 의 {}
                    elif c == "(" and cur[0].words:
                        pass                                    # 인자 자리의 (...) 는 낱말(하위 명령)
                    elif c in "{}" and not self.ps and not self.standalone(i):
                        pass                                    # bash 중괄호 펼침 {a,b}
                    else:
                        end(c)
                        i += 1
                        continue
                w, i = self.read_word(i)
                cur[0].words.append(w)
            end(None)
            if stop:
                raise ParseError(f"{stop} 이 안 닫힘")
            if pending:
                raise ParseError("heredoc 이 안 끝남")
            return cmds, i
        finally:
            self.stops.pop()
            self.depth -= 1

    def standalone(self, i):
        nxt = self.s[i + 1:i + 2]
        return nxt == "" or nxt in " \t\r\n;|&)"

    def skip_space(self, i):
        while i < len(self.s) and self.s[i] in " \t":
            i += 1
        return i

    def redirect(self, m, cmd, pending):
        op = m.group(0).lstrip("0123456789&*")
        i = self.skip_space(m.end())
        if i >= len(self.s) or self.s[i] in "\n;|":
            raise ParseError("리다이렉트 대상 없음")
        if op in ("<<", "<<-"):
            w, i = self.read_word(i)
            raw = self.s[w.start:w.end]
            pending.append((w.value, op == "<<-", any(q in raw for q in "'\"\\"), cmd))
            return i
        w, i = self.read_word(i)
        if op == "<<<":
            cmd.herestrings.append(w)
        elif op in (">&", "<&") and re.fullmatch(r"\d+|-", w.value):
            pass                                                # 2>&1 같은 번호 잇기
        else:
            cmd.redirs.append((op, w))
        return i

    def read_heredocs(self, i, pending):
        s, n = self.s, len(self.s)
        for delim, strip, quoted, cmd in pending:
            start = i
            while True:
                j = s.find("\n", i)
                line = s[i:n if j < 0 else j].rstrip("\r")
                if (line.lstrip("\t") if strip else line) == delim:
                    cmd.heredocs.append(Heredoc(start, i, quoted))
                    i = n if j < 0 else j + 1
                    break
                if j < 0:
                    raise ParseError(f"heredoc {delim} 이 안 끝남")
                i = j + 1
        return i

    def sub(self, i, stop):
        """i 는 안쪽 시작. (안쪽 끝, 다음 위치, 명령들)"""
        cmds, j = self.parse(i, stop=stop)
        return j - 1, j, cmds

    def read_word(self, i):
        s, n = self.s, len(self.s)
        start, buf, subs, unsafe = i, [], [], False
        if self.ps and s.startswith(("@'", '@"'), i) and s[i + 2:i + 3] in ("\n", "\r"):
            close = "\n" + s[i + 1] + "@"
            j = s.find(close, i + 2)
            if j < 0:
                raise ParseError("here-string 이 안 끝남")
            body = s[i + 2:j]
            return Word(start, j + len(close), body, [], s[i + 1] == '"' and "$" in body, True), j + len(close)
        quoted = s[i] in "'\""
        while i < n:
            c = s[i]
            if c in " \t\r\n;|<>":
                break
            if c == "&" and not self.ps:
                break
            if c == ")" or (c == "`" and not self.ps and "`" in self.stops[-1:]):
                break
            if self.ps and c in "{}":
                break
            if s.startswith(self.esc + "\n", i):
                break
            if c == "'":
                if self.ps:
                    j = i + 1
                    while True:
                        k = s.find("'", j)
                        if k < 0:
                            raise ParseError("' 가 안 닫힘")
                        if s[k + 1:k + 2] == "'":
                            j = k + 2
                            continue
                        break
                else:
                    k = s.find("'", i + 1)
                    if k < 0:
                        raise ParseError("' 가 안 닫힘")
                buf.append(s[i + 1:k])
                i = k + 1
                continue
            if c == '"':
                i = self.read_dquote(i, buf, subs)
                continue
            if c == "$" and s[i + 1:i + 2] == "(":
                a = i + 2
                b, j, cmds = self.sub(a, ")")
                subs.append((a, b, cmds))
                buf.append(s[i:j])
                i = j
                continue
            if c == "$" and s[i + 1:i + 2] == "{":
                k = s.find("}", i)
                if k < 0:
                    raise ParseError("${ 가 안 닫힘")
                buf.append(s[i:k + 1])
                i = k + 1
                continue
            if c == "$" and s[i + 1:i + 2] == "'" and not self.ps:
                j = i + 2
                while j < n and s[j] != "'":
                    j += 2 if s[j] == "\\" else 1
                if j >= n:
                    raise ParseError("$' 가 안 닫힘")
                buf.append(s[i + 2:j])
                unsafe = True                                   # \x2e 같은 것을 풀지 않는다
                i = j + 1
                continue
            if c == "`" and not self.ps:
                a = i + 1
                b, j, cmds = self.sub(a, "`")
                subs.append((a, b, cmds))
                buf.append(s[i:j])
                i = j
                continue
            if c == self.esc:
                buf.append(s[i:i + 2])
                i += 2
                continue
            if c == "(":
                a = i + 1
                b, j, cmds = self.sub(a, ")")
                subs.append((a, b, cmds))
                buf.append(s[i:j])
                i = j
                continue
            buf.append(c)
            i += 1
        if i == start:
            raise ParseError(f"낱말을 못 읽음: {s[i:i + 10]!r}")
        return Word(start, i, "".join(buf), subs, unsafe, quoted), i

    def read_dquote(self, i, buf, subs):
        s, n = self.s, len(self.s)
        j = i + 1
        while j < n:
            c = s[j]
            if c == '"':
                if self.ps and s[j + 1:j + 2] == '"':
                    j += 2
                    continue
                buf.append(s[i + 1:j])
                return j + 1
            if c == self.esc:
                j += 2
                continue
            if c == "$" and s[j + 1:j + 2] == "(":
                a = j + 2
                b, k, cmds = self.sub(a, ")")
                subs.append((a, b, cmds))
                j = k
                continue
            if c == "`" and not self.ps:
                a = j + 1
                b, k, cmds = self.sub(a, "`")
                subs.append((a, b, cmds))
                j = k
                continue
            j += 1
        raise ParseError('" 가 안 닫힘')


def parse(text, ps=False):
    return Parser(text, ps).parse()[0]


def all_cmds(cmds):
    for c in cmds:
        yield c
        for w in c.words + [w for _, w in c.redirs] + c.herestrings:
            for _, _, sub in w.subs:
                yield from all_cmds(sub)


def pipelines(cmds):
    out, cur = [], []
    for c in cmds:
        cur.append(c)
        if c.sep != "|":
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def base(value):
    v = re.split(r"[\\/]", value.strip("'\""))[-1].lower()
    return v[:-4] if v.endswith(".exe") else v


WRAPPERS = {"sudo", "nohup", "time", "command", "builtin", "exec", "nice", "stdbuf", "ionice", "if", "then", "else",
            "elif", "while", "until", "do", "!"}


def split_name(cmd):
    """(이름, 인자 낱말들). 앞의 VAR=값, sudo·env·timeout·while·do 같은 감싸개는 건너뛴다."""
    words, i = cmd.words, 0
    while i < len(words):
        v = words[i].value
        if re.match(r"^[A-Za-z_]\w*=", v) and not words[i].quoted:
            i += 1
            continue
        b = base(v)
        if b in WRAPPERS or b in ("env", "timeout"):
            i += 1
            while i < len(words) and (words[i].value.startswith("-") or
                                      (b == "env" and re.match(r"^[A-Za-z_]\w*=", words[i].value))):
                i += 1
            if b == "timeout" and i < len(words):
                i += 1
            continue
        return b, words[i + 1:]
    return None, []


# ---- 명령 이름 묶음 -----------------------------------------------------------
ECHO = {"echo", "printf", "write-output", "write-host", "write"}
GREPS = {"grep", "egrep", "fgrep"}
# 표준 입력을 데이터로만 쓰는 명령: 이 앞 단계의 데이터는 가려도 된다
SAFE_SINK = {"head", "tail", "grep", "egrep", "fgrep", "rg", "sort", "uniq", "wc", "cut", "tr", "sed", "awk", "gawk",
             "cat", "tee", "less", "more", "column", "nl", "tac", "jq", "base64", "xxd", "od", "iconv", "diff", "git",
             "out-file", "set-content", "add-content", "out-null", "select-object", "measure-object", "sort-object",
             "format-table", "format-list", "out-string", "select-string", "sls", "where-object", "clip", "findstr"}
HEREDOC_DATA = SAFE_SINK | ECHO
READERS = {"cat", "head", "tail", "less", "more", "strings", "xxd", "od", "hexdump", "base64", "nl", "tac", "rev",
           "sed", "awk", "gawk", "cut", "sort", "uniq", "diff", "cmp", "grep", "egrep", "fgrep", "rg", "wc", "cp",
           "mv", "tar", "zip", "gzip", "bzip2", "xz", "7z", "iconv", "openssl", "md5sum", "sha1sum", "sha256sum",
           "sha512sum", "dd", "source", ".", "type", "jq", "file", "curl", "scp", "rsync", "robocopy", "copy",
           "get-content", "gc", "select-string", "sls", "copy-item", "cpi", "move-item", "mi", "format-hex", "fhx",
           "import-csv", "ipcsv", "import-clixml", "get-filehash", "compress-archive", "findstr", "foreach-object",
           "%", "foreach"}
PS_READERS = {"get-content", "gc", "cat", "type", "select-string", "sls", "copy-item", "cpi", "cp", "copy",
              "move-item", "mi", "mv", "format-hex", "fhx", "import-csv", "ipcsv", "import-clixml",
              "foreach-object", "%", "compress-archive", "findstr"}
PS_LISTING = {"get-childitem", "gci", "ls", "dir", "get-item", "gi", "resolve-path", "rvpa"}
COPIERS = {"cp", "tar", "zip", "7z", "rsync", "robocopy", "copy-item", "cpi", "compress-archive", "copy", "xcopy"}
FIND_SAFE = {"ls", "stat", "echo", "printf", "basename", "dirname", "du", "test", "true"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "ash"}
PS_SHELLS = {"powershell", "pwsh"}
LOOP_PS = {"_", "psitem", "input"}


def is_python(name):
    return bool(name) and bool(re.fullmatch(r"python[\d.]*w?|py", name))


# ---- 데이터 자리 찾기 ----------------------------------------------------------

def opt_scan(args, short_val, long_val, explicit_short="e", explicit_long=("--regexp",)):
    """grep 꼴 옵션 읽기 → (무늬 낱말들, 파일 낱말들, 옵션 값들 {이름: [값]}, 짧은 깃발 글자들)."""
    explicit = False
    for a in args:
        v = a.value
        if v == "--":
            break
        if v.startswith("--"):
            if v.split("=")[0] in explicit_long + ("--file",):
                explicit = True
        elif v.startswith("-") and len(v) > 1:
            for ch in v[1:]:
                if ch in explicit_short + "f":
                    explicit = True
                if ch in short_val:
                    break
    pats, files, vals, flags = [], [], {}, set()
    i, endopts, got_pat = 0, False, False
    while i < len(args):
        a, v = args[i], args[i].value
        if not endopts and v == "--":
            endopts = True
        elif not endopts and v.startswith("--") and len(v) > 2:
            key, eq, val = v.partition("=")
            if key in explicit_long:
                pats.append(a if eq else (args[i + 1] if i + 1 < len(args) else a))
                i += 0 if eq else 1
            elif key in long_val and not eq:
                vals.setdefault(key, []).append(args[i + 1].value if i + 1 < len(args) else "")
                i += 1
            else:
                vals.setdefault(key, []).append(val if eq else "")
        elif not endopts and v.startswith("-") and len(v) > 1:
            j = 1
            while j < len(v):
                ch = v[j]
                if ch in short_val:
                    rest = v[j + 1:]
                    target = a if rest else (args[i + 1] if i + 1 < len(args) else None)
                    if not rest:
                        i += 1
                    if ch in explicit_short and target is not None:
                        pats.append(target)
                    else:
                        vals.setdefault("-" + ch, []).append(rest or (target.value if target else ""))
                    break
                flags.add(ch)
                j += 1
        elif not explicit and not got_pat:
            pats.append(a)
            got_pat = True
        else:
            files.append(a)
        i += 1
    return pats, files, vals, flags


GREP_SHORT_VAL, GREP_LONG_VAL = "efmABCdD", ("--file", "--max-count", "--after-context", "--before-context",
                                              "--context", "--directories", "--devices", "--include", "--exclude",
                                              "--exclude-dir", "--exclude-from", "--label", "--binary-files")
RG_SHORT_VAL, RG_LONG_VAL = "efgtTmABCMjrEd", ("--file", "--glob", "--iglob", "--type", "--type-not", "--max-count",
                                                "--after-context", "--before-context", "--context", "--max-columns",
                                                "--threads", "--replace", "--encoding", "--max-depth", "--type-add",
                                                "--ignore-file", "--pre", "--sort", "--sortr")


def git_sub(args):
    """git 의 하위 명령 위치(앞의 -C 폴더, -c 키=값 같은 것 건너뛰기). (하위 명령 이름, 그 뒤 인자들)"""
    i = 0
    while i < len(args):
        v = args[i].value
        if v in ("-C", "-c", "--git-dir", "--work-tree", "--namespace"):
            i += 2
            continue
        if v.startswith("-"):
            i += 1
            continue
        return v.lower(), args[i + 1:]
    return None, []


def select_string(args):
    """Select-String → (무늬 낱말들, 경로 낱말들)."""
    pats, paths, pos, i = [], [], [], 0
    switches = {"-simplematch", "-casesensitive", "-quiet", "-list", "-notmatch", "-allmatches", "-raw",
                "-noemphasis"}
    while i < len(args):
        lv = args[i].value.lower()
        if lv.startswith("-") and len(lv) > 1:
            name = lv.split(":")[0]
            if len(name) >= 5 and "-pattern".startswith(name):
                if i + 1 < len(args):
                    pats.append(args[i + 1])
                i += 2
                continue
            if name in switches:
                i += 1
                continue
            if name in ("-path", "-literalpath", "-lp", "-pspath") and i + 1 < len(args):
                paths.append(args[i + 1])
            i += 2
            continue
        pos.append(args[i])
        i += 1
    if not pats and pos:
        pats.append(pos.pop(0))
    return pats, paths + pos


def commit_message_words(args):
    """git commit 인자 중 커밋 글 낱말들, -F 가 '-' 인가."""
    out, from_stdin, i = [], False, 0
    while i < len(args):
        v = args[i].value
        if v in ("-m", "--message") and i + 1 < len(args):
            out.append(args[i + 1])
            i += 2
            continue
        if v.startswith("--message="):
            out.append(args[i])
        elif v in ("-F", "--file") and i + 1 < len(args):
            from_stdin = from_stdin or args[i + 1].value == "-"
            i += 2
            continue
        elif v.startswith("--file="):
            from_stdin = from_stdin or v == "--file=-"
        elif re.match(r"^-[a-zA-Z]+$", v):
            if v.endswith("m") and i + 1 < len(args):        # -am "글"
                out.append(args[i + 1])
                i += 2
                continue
            if v.endswith("F") and i + 1 < len(args):
                from_stdin = from_stdin or args[i + 1].value == "-"
                i += 2
                continue
        elif re.match(r"^-[a-zA-Z]*m.", v):                  # -m글
            out.append(args[i])
        i += 1
    return out, from_stdin


def python_parts(args):
    """python 인자 → (코드 낱말 또는 None, 스크립트 값 또는 None, 모듈 또는 None)."""
    i = 0
    while i < len(args):
        v = args[i].value
        if v == "-c":
            return (args[i + 1] if i + 1 < len(args) else None), None, None
        if v.startswith("-c") and len(v) > 2:
            return args[i], None, None
        if v == "-m":
            return None, None, (args[i + 1].value if i + 1 < len(args) else "")
        if v in ("-W", "-X"):
            i += 2
            continue
        if v == "-":
            return None, "-", None
        if v.startswith("-"):
            i += 1
            continue
        return None, v, None
    return None, None, None


DB_ACCESS_RE = re.compile(
    r"(?i)connect\s*\(|psycopg|mixdb|sqlalchemy|\.execute\s*\(|subprocess|\bos\s*\.\s*(?:system|popen|exec|spawn)"
    r"|runpy|__import__|importlib|\bexec\s*\(|\beval\s*\(|\bcompile\s*\(|\bpsql\b|\bdocker\b|ctypes|pg_restore"
    r"|dropdb|createdb|\bimport\s+migrate_|\bfrom\s+migrate_|getattr\s*\(")


# ---- 막을 꼴(새로 막는 것) ---------------------------------------------------------

def dir_has_secret(p, limit=20000):
    n = 0
    for _, dirs, files in os.walk(p):
        for name in dirs + files:
            n += 1
            if n > limit or SECRET_NAME_RE.match(name):
                return True
    return False


def resolve(value, cwd):
    p = Path(os.path.expandvars(os.path.expanduser(value)))
    return p if p.is_absolute() else Path(cwd) / p


def unsafe_dir(word, cwd):
    """폴더 통째 읽기 대상이 비밀 파일을 품고 있거나 알 수 없으면 True."""
    v = word.value
    if word.subs or word.unsafe or re.search(r"[$`*?\[{%]", v):
        return True
    p = resolve(v, cwd)
    try:
        if not p.is_dir():
            return False
        # 작업 폴더·홈·그 위는 지금 비밀 파일이 없어도(다른 worktree) 늘 위험으로 본다
        for top in (hc.ROOT, Path.home()):
            if _inside(top, p):
                return True
        return dir_has_secret(p)
    except OSError:
        return True


def glob_hits_secret(word, cwd):
    """와일드카드 낱말이 비밀 파일에 맞을 수 있으면 True(점 파일도 맞는다고 본다)."""
    v = word.value.replace("\\", "/")
    if not re.search(r"[*?\[]", v):
        return False
    head, tail = os.path.split(v)
    if re.search(r"[*?\[$`]", head):
        return True
    # 점으로 시작하거나 비밀 이름 조각이 든 무늬는, 폴더에 무엇이 있든 비밀 파일 이름에 맞을 수 있으면 막는다.
    # 깨끗한 clone 처럼 지금 비밀 파일이 없어도 같은 명령은 같은 판정. 셸의 * 는 점 파일에 맞지 않는다
    if tail.startswith(".") or re.search(r"(?i)env|pass|secret", tail):
        if any(fnmatch.fnmatch(n, tail) and (tail.startswith(".") or not n.startswith("."))
               for n in SECRET_SAMPLES + ("secrets",)):
            return True
    try:
        names = os.listdir(resolve(head or ".", cwd))
    except OSError:
        return False
    return any(fnmatch.fnmatch(n, tail) and (SECRET_NAME_RE.match(n) or n.lower() == "secrets") for n in names)


def safe_includes(vals):
    globs = vals.get("--include", [])
    return bool(globs) and not any(fnmatch.fnmatch(s, g) for g in globs for s in SECRET_SAMPLES)


INSPECT_UNSAFE_FMT = re.compile(r"(?i)env|config|json|mounts|args|cmd|labels|\{\{\s*\.\s*\}\}|secret")


def docker_block(name, args):
    """docker 로 컨테이너 환경 변수·설정을 보거나 볼륨을 지우는 꼴이면 (종류, 이유)."""
    vals = [a.value for a in args]
    i = 0
    if name == "docker":
        while i < len(vals) and vals[i].startswith("-"):
            i += 2 if vals[i] in ("-H", "--host", "--context", "-c", "--config", "-l", "--log-level") else 1
        sub = vals[i:]
        if sub[:1] == ["container"]:
            sub = sub[1:]
        if not sub:
            return None
        if sub[0] == "compose":
            return compose_block(sub[1:])
        return docker_sub_block(sub)
    if name == "docker-compose":
        return compose_block(vals)
    return None


def env_shown(cmd_words):
    if not cmd_words:
        return False
    head = base(cmd_words[0])
    if any("/environ" in w for w in cmd_words):
        return True
    if head in ("env", "printenv"):
        return True
    if head in ("export", "set", "declare", "typeset") and (len(cmd_words) == 1 or cmd_words[1] in ("-p", "-x")):
        return True
    if head in SHELLS or head in PS_SHELLS:
        script = " ".join(cmd_words[1:])
        return bool(re.search(r"\b(env|printenv|export|declare|set)\b|\$\{?\w|/environ|\$env:", script))
    return False


def skip_opts(vals, with_value):
    i = 0
    while i < len(vals) and vals[i].startswith("-"):
        i += 2 if vals[i] in with_value else 1
    return i


ENV_MSG = "컨테이너의 환경 변수·설정을 보지 않는다. 비밀 값(API 키, DB 비밀번호)이 나온다 (CLAUDE.md '하지 말 것')"


def docker_sub_block(sub):
    head = sub[0]
    if head == "inspect":
        fmt = next((sub[k + 1] for k, v in enumerate(sub[:-1]) if v in ("-f", "--format")), None)
        fmt = fmt or next((v.split("=", 1)[1] for v in sub if v.startswith("--format=")), None)
        if not fmt or INSPECT_UNSAFE_FMT.search(fmt):
            return "비밀파일", "docker inspect 는 환경 변수(비밀 값)를 보여 준다. 상태만 보려면 --format '{{.State.Health.Status}}'"
        return None
    if head == "exec":
        i = 1 + skip_opts(sub[1:], {"-e", "--env", "--env-file", "-u", "--user", "-w", "--workdir",
                                    "--detach-keys"})
        if env_shown(sub[i + 1:]):
            return "비밀파일", ENV_MSG
        return None
    if head == "run":
        i = 1 + skip_opts(sub[1:], {"-e", "--env", "--env-file", "-u", "--user", "-w", "--workdir", "--name",
                                    "--entrypoint", "-p", "--publish", "-v", "--volume", "-l", "--label",
                                    "--network", "--mount"})
        if env_shown(sub[i + 1:]):
            return "비밀파일", ENV_MSG
        return None
    if head == "volume" and sub[1:2] and sub[1] in ("rm", "remove", "prune"):
        return "DB구조", "docker volume rm·prune 은 DB 데이터를 지운다. 하지 않는다"
    if head == "system" and sub[1:2] == ["prune"] and "--volumes" in sub:
        return "DB구조", "docker system prune --volumes 는 DB 데이터를 지운다. 하지 않는다"
    return None


def compose_block(vals):
    i = skip_opts(vals, {"-f", "--file", "-p", "--project-name", "--env-file", "--profile", "--project-directory",
                         "--ansi", "--progress", "--parallel"})
    sub = vals[i:]
    if not sub:
        return None
    if sub[0] == "config":
        if "--quiet" in sub or "-q" in sub:
            return None
        return "비밀파일", "docker compose config 는 환경 변수와 비밀 값을 펼쳐 보여 준다. 문법 확인은 --quiet"
    if sub[0] in ("exec", "run"):
        j = 1 + skip_opts(sub[1:], {"-e", "--env", "-u", "--user", "-w", "--workdir", "--index", "--name",
                                    "--entrypoint", "-p", "--publish", "-v", "--volume", "-l", "--label"})
        if env_shown(sub[j + 1:]):
            return "비밀파일", ENV_MSG
    return None


def copy_sources(name, args):
    """복사·묶기 명령의 원본 낱말들(받는 쪽은 뺀다). 모르면 전부."""
    pos, skip = [], False
    for j, w in enumerate(args):
        v = w.value.lower()
        if skip:
            skip = False
            continue
        if v in ("-destination", "-t", "--target-directory"):
            skip = True
            continue
        if v.startswith("-") or (name in ("robocopy", "xcopy", "copy") and v.startswith("/")):
            continue
        pos.append(w)
    if name in ("cp", "copy", "xcopy", "copy-item", "cpi", "rsync") and len(pos) > 1:
        return pos[:-1]
    if name == "robocopy":
        return pos[:1]
    return pos


FOLDER_MSG = ("비밀 파일이 든 폴더를 통째로 읽는다({what}). 파일을 정해 읽거나 git grep·--include=*.py 처럼 "
              "비밀 파일을 빼고 읽는다 (CLAUDE.md '하지 말 것')")


# ---- 분석 ---------------------------------------------------------------------

class Analysis:
    def __init__(self):
        self.data, self.code, self.blocks = [], [], []


def word_pieces(w):
    """낱말 자리에서 하위 명령($(...)) 자리를 뺀 조각들."""
    out, cur = [], w.start
    for a, b, _ in sorted(w.subs):
        out.append((cur, max(cur, a - 2)))
        cur = b + 1
    out.append((cur, w.end))
    return [(a, b) for a, b in out if b > a]


def mask_word(an, w):
    if not w.unsafe:
        an.data.extend(word_pieces(w))


def loop_vars(cmds, ps):
    names = set(LOOP_PS) if ps else set()
    for c in all_cmds(cmds):
        name, args = split_name(c)
        vals = [a.value for a in args]
        if name == "for" and vals:
            names.add(vals[0].lower())
        elif name == "read":
            k = 0
            while k < len(vals):
                if vals[k] in ("-p", "-d", "-n", "-N", "-t", "-u", "-a"):
                    k += 2
                    continue
                if not vals[k].startswith("-"):
                    names.add(vals[k].lower())
                k += 1
        elif name == "foreach" and args:
            names.update(n.lower() for n in re.findall(r"\$(\w+)\s+in\b", args[0].value, re.I))
    return names


def uses_loop_var(w, names):
    if not names:
        return False
    return bool(re.search(r"\$\{?(" + "|".join(map(re.escape, names)) + r")\b", w.value, re.I))


def analyze(text, ps=False, cwd=None, depth=0):
    """쪼개지 못하면 None."""
    try:
        cmds = parse(text, ps)
    except (ParseError, RecursionError, IndexError):
        return None
    an = Analysis()
    walk(cmds, text, ps, cwd or str(hc.ROOT), an, loop_vars(cmds, ps), depth)
    return an


def walk(cmds, text, ps, cwd, an, loops, depth):
    for pipe in pipelines(cmds):
        for k, cmd in enumerate(pipe):
            look_cmd(cmd, pipe, k, text, ps, cwd, an, loops, depth)
            for w in cmd.words + [w for _, w in cmd.redirs] + cmd.herestrings:
                for _, _, sub in w.subs:
                    walk(sub, text, ps, cwd, an, loops, depth)


def look_cmd(cmd, pipe, k, text, ps, cwd, an, loops, depth):
    if ps and len(cmd.words) == 1 and cmd.words[0].quoted:       # PowerShell 의 글 값('...', @'...'@)
        if k + 1 < len(pipe):
            nxt, nargs = split_name(pipe[k + 1])
            if is_python(nxt) and python_parts(nargs)[1] in ("-", None):
                code_region(an, text, cmd.words[0].start, cmd.words[0].end)
        return
    name, args = split_name(cmd)
    if name is None:
        return
    later = [split_name(c)[0] for c in pipe[k + 1:]]
    sink_safe = all(n in SAFE_SINK for n in later)

    # 데이터 자리 가리기
    if sink_safe:
        if name in ECHO:
            for w in args:
                mask_word(an, w)
        elif name in GREPS:
            for w in opt_scan(args, GREP_SHORT_VAL, GREP_LONG_VAL)[0]:
                mask_word(an, w)
        elif name == "rg":
            for w in opt_scan(args, RG_SHORT_VAL, RG_LONG_VAL)[0]:
                mask_word(an, w)
        elif name in ("select-string", "sls"):
            for w in select_string(args)[0]:
                mask_word(an, w)
        elif name == "git":
            sub, sargs = git_sub(args)
            if sub == "grep":
                for w in opt_scan(sargs, "efABCm", ("--file", "--max-count", "--context", "--after-context",
                                                    "--before-context", "--max-depth"))[0]:
                    mask_word(an, w)
            elif sub == "commit":
                for w in commit_message_words(sargs)[0]:
                    mask_word(an, w)
        if name in HEREDOC_DATA:
            for h in cmd.heredocs:
                body = text[h.start:h.end]
                if h.quoted or not re.search(r"\$\(|`", body):
                    an.data.append((h.start, h.end))
            for w in cmd.herestrings:
                mask_word(an, w)

    # python 코드: DB 접속·실행 흔적이 없으면 DB 검사에서 가린다
    if is_python(name):
        code, script, module = python_parts(args)
        if code is not None:
            code_region(an, text, code.start, code.end)
        if script == "-" or (script is None and code is None and module is None):
            for h in cmd.heredocs:
                code_region(an, text, h.start, h.end)
            for w in cmd.herestrings:
                code_region(an, text, w.start, w.end)
            if k > 0:
                prev = pipe[k - 1]
                pname, pargs = split_name(prev)
                if pname in ECHO:
                    for w in pargs:
                        code_region(an, text, w.start, w.end)
                elif pname == "cat":
                    for h in prev.heredocs:
                        code_region(an, text, h.start, h.end)

    # 새로 막는 꼴
    block = structural(cmd, name, args, pipe, k, ps, cwd, loops, depth)
    if block:
        an.blocks.append(block)


def code_region(an, text, a, b):
    if not DB_ACCESS_RE.search(text[a:b]):
        an.code.append((a, b))


def structural(cmd, name, args, pipe, k, ps, cwd, loops, depth):
    vals = [a.value for a in args]
    # 폴더 통째로 읽기
    if name in GREPS:
        pats, files, opts, flags = opt_scan(args, GREP_SHORT_VAL, GREP_LONG_VAL)
        rec = ("r" in flags or "R" in flags or "--recursive" in opts or "--dereference-recursive" in opts
               or "recurse" in opts.get("-d", []) + opts.get("--directories", []))
        if rec and not safe_includes(opts):
            targets = files or [Word(0, 0, ".", [])]
            if any(unsafe_dir(w, cwd) for w in targets):
                return "비밀파일", FOLDER_MSG.format(what=name + " -r")
    if name == "rg":
        pats, files, opts, flags = opt_scan(args, RG_SHORT_VAL, RG_LONG_VAL)
        unignore = "u" in flags or "." in flags or any(o.startswith(("--no-ignore", "--hidden", "--unrestricted"))
                                                       for o in opts)
        if unignore and not opts.get("--glob") and not opts.get("-g"):
            targets = files or [Word(0, 0, ".", [])]
            if any(unsafe_dir(w, cwd) for w in targets):
                return "비밀파일", FOLDER_MSG.format(what="rg --hidden/--no-ignore")
    if name == "find":
        for j, v in enumerate(vals):
            if v in ("-exec", "-execdir", "-ok", "-okdir") and j + 1 < len(vals) and base(vals[j + 1]) not in FIND_SAFE:
                return "비밀파일", FOLDER_MSG.format(what=f"find {v} {base(vals[j + 1])}")
    if name == "xargs":
        j = 0
        while j < len(vals) and vals[j].startswith("-"):
            v = vals[j]
            if v in ("-I", "-n", "-P", "-L", "-d", "-E", "-s", "-a") or (
                    v.startswith("--") and "=" not in v and v in ("--arg-file", "--delimiter", "--max-args",
                                                                  "--max-procs", "--max-lines", "--max-chars",
                                                                  "--eof")):
                j += 2
            else:
                j += 1
        if j < len(vals) and base(vals[j]) not in FIND_SAFE:
            return "비밀파일", FOLDER_MSG.format(what=f"xargs {base(vals[j])}")
    if ps and name in PS_READERS and any(split_name(c)[0] in PS_LISTING for c in pipe[:k]):
        return "비밀파일", FOLDER_MSG.format(what=f"목록 | {name}")
    if name in COPIERS:
        for w in copy_sources(name, args):
            if glob_hits_secret(w, cwd) or (not re.search(r"[*?\[]", w.value) and unsafe_dir(w, cwd)):
                return "비밀파일", FOLDER_MSG.format(what=f"{name} {w.value}")
    # 읽기 명령에 알 수 없는 파일 이름
    if name in READERS or (ps and name in PS_READERS):
        if name in GREPS:
            files = opt_scan(args, GREP_SHORT_VAL, GREP_LONG_VAL)[1]
        elif name == "rg":
            files = opt_scan(args, RG_SHORT_VAL, RG_LONG_VAL)[1]
        elif name in ("select-string", "sls"):
            files = select_string(args)[1]
        else:
            files = args
        files = files + [w for op, w in cmd.redirs if op == "<"]
        for w in files:
            if w.subs or w.unsafe:
                return "비밀파일", f"읽기 명령({name})에 $(...)·(...) 로 만든 파일 이름이 온다. 무엇을 여는지 알 수 없어 막는다"
            if uses_loop_var(w, loops):
                return "비밀파일", f"읽기 명령({name})에 반복 변수로 받은 파일 이름이 온다. 무엇을 여는지 알 수 없어 막는다"
            if glob_hits_secret(w, cwd):
                return "비밀파일", f"읽기 명령({name})의 와일드카드({w.value})가 비밀 파일에 맞는다"
    # 컨테이너 환경 변수, 볼륨 지우기
    if name in ("docker", "docker-compose"):
        b = docker_block(name, args)
        if b:
            return b
    # 감싼 셸: 안쪽 글도 쪼개 본다
    if name in PS_SHELLS and any(v.lower() in ("-encodedcommand", "-enc", "-e", "-ec") for v in vals):
        return "비밀파일", "powershell -EncodedCommand 는 무엇을 하는지 볼 수 없어 막는다"
    inner, inner_ps = None, False
    if name in SHELLS:
        for j, v in enumerate(vals):
            if re.fullmatch(r"-[a-z]*c", v) and j + 1 < len(vals):
                inner = vals[j + 1]
                break
    elif name in PS_SHELLS:
        for j, v in enumerate(vals):
            if v.lower() in ("-c", "-command", "-com", "-comm", "-comma", "-comman"):
                inner, inner_ps = " ".join(vals[j + 1:]), True
                break
    elif name == "cmd":
        for j, v in enumerate(vals):
            if v.lower() in ("/c", "/k"):
                inner = " ".join(vals[j + 1:])
                break
    elif name == "eval":
        inner = " ".join(vals)
    elif name in ("iex", "invoke-expression"):
        inner, inner_ps = " ".join(vals), True
    if inner is not None:
        if depth > 5:
            return "비밀파일", "감싼 셸이 너무 깊어 판단할 수 없어 막는다"
        sub = analyze(inner, inner_ps, cwd, depth + 1)
        if sub is None:
            b = fallback_block(inner)
            if b:
                return b
        elif sub.blocks:
            return sub.blocks[0]
    return None


FALLBACK_RES = [
    (re.compile(r"(?i)\bdocker\b[^\n;|&]*\binspect\b"), "비밀파일", ENV_MSG),
    (re.compile(r"(?i)\bprintenv\b|/environ\b"), "비밀파일", ENV_MSG),
    (re.compile(r"(?i)\bdocker\b[^\n;|&]*\bexec\b[^\n;|&]*\benv\b"), "비밀파일", ENV_MSG),
    (re.compile(r"(?i)\bdocker[\s-]+compose\b[^\n;|&]*\bconfig\b(?![^\n;|&]*(?:--quiet|\s-q\b))"), "비밀파일", ENV_MSG),
    (re.compile(r"(?i)\bdocker\b[^\n;|&]*\bvolume\s+(?:rm|remove|prune)\b"), "DB구조", "docker 볼륨 지우기는 하지 않는다"),
    (re.compile(r"(?i)\bdocker\b[^\n;|&]*\bsystem\s+prune\b[^\n;|&]*--volumes"), "DB구조", "docker 볼륨 지우기는 하지 않는다"),
]


def fallback_block(text):
    for pat, kind, msg in FALLBACK_RES:
        if pat.search(text):
            return kind, msg + " (명령을 쪼개 보지 못해 글자로 판단)"
    return None


def masked(text, spans):
    if not spans:
        return text
    chars = list(text)
    for a, b in spans:
        for j in range(max(0, a), min(len(chars), b)):
            if chars[j] != "\n":
                chars[j] = " "
    return "".join(chars)


def shell_views(cmd, ps=False, cwd=None):
    """(비밀 검사용 글, DB 검사용 글, 새로 막을 것 목록, 쪼갰는가)."""
    an = None
    try:
        an = analyze(cmd, ps, cwd)
    except Exception:  # noqa: BLE001 — 분석이 죽으면 예전 방식(글자 검사)으로
        an = None
    if an is None:
        raw = strip_git_messages(cmd)
        fb = fallback_block(cmd)
        return cmd, raw, [fb] if fb else [], False
    secret_text = masked(cmd, an.data)
    return secret_text, masked(cmd, an.data + an.code), an.blocks, True


def check_secret(tool, tool_input, cwd=None):
    if tool in FILE_TOOLS:
        for key in PATH_KEYS:
            hit = secret_hit(str(tool_input.get(key) or ""))
            if hit:
                return f"비밀번호 파일({hit})은 열지 않는다 (CLAUDE.md '하지 말 것')"
    if tool in SHELL_TOOLS:
        text, _, blocks, parsed = shell_views(tool_input.get("command", ""), tool == "PowerShell", cwd)
        hit = secret_hit(text)
        if not hit and parsed and tool == "Bash":
            hit = secret_hit(text.replace("\\", "").replace("'", "").replace('"', ""))  # '.e'"nv", .e\nv
        if hit:
            return (f"셸 명령에 비밀번호 파일({hit})이 나온다. cat·type·Get-Content 등 어떤 방법으로도 "
                    "읽거나 옮기지 않는다 (CLAUDE.md '하지 말 것')")
        for kind, reason in blocks:
            if kind == "비밀파일":
                return reason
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
# git 커밋 글에는 무슨 낱말이든 나올 수 있으니 DB 검사에서는 뺀다(쪼개지 못했을 때의 예전 방식)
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


def check_db(cmd, cwd=None, ps=False):
    _, text, _, _ = shell_views(cmd, ps, cwd)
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


# ---- 4. 그 밖의 '하지 말 것': 서버 접속(ssh·scp), docker compose down -v, 볼륨 지우기 ----
# settings.json 의 Bash(ssh:*) 거부는 Bash 도구에만 걸리고 PowerShell·명령 중간의 ssh 는 못 본다
SSH_RE = re.compile(r"(?im)(?:^|[;&|(`{])\s*(?:sudo\s+|&\s*)?['\"]?(?:[\w:\\/.-]*[\\/])?(ssh|scp)(?:\.exe)?['\"]?(?=\s|$)")  # 명령 자리의 ssh
DOWN_V_RE = re.compile(r"(?i)\bdocker[\s-]+compose\b[^;&|\n]*\bdown\b[^;&|\n]*(?:\s-v\b|--volumes)")


def check_other(cmd, ps=False, cwd=None):
    text = strip_git_messages(cmd)
    if SSH_RE.search(text):
        return "서버", "실제 서버에 ssh·scp 로 접속하지 않는다. 서버 쪽은 가짜로 시험하고 실제 실행은 진우가 한다"
    if DOWN_V_RE.search(text):
        return "DB구조", "docker compose down -v 는 DB 데이터를 지운다. 하지 않는다"
    _, _, blocks, _ = shell_views(cmd, ps, cwd)
    for kind, reason in blocks:
        if kind == "DB구조":
            return kind, reason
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
    cwd = event.get("cwd")
    ps = tool == "PowerShell"
    reason = check_secret(tool, tool_input, cwd)
    kind = "비밀파일"
    if not reason and tool in SHELL_TOOLS:
        reason = check_db(tool_input.get("command", ""), cwd, ps)
        kind = "DB구조"
    if not reason and tool in SHELL_TOOLS:
        kind, reason = check_other(tool_input.get("command", ""), ps, cwd)
    if not reason and tool in EDIT_TOOLS:
        kind, reason = "폴더밖", check_outside(tool, tool_input, cwd)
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
    except BaseException as e:  # noqa: BLE001  오류면 막는다
        hc.log("막음", "훅오류", type(e).__name__)
        sys.stderr.write(f"[하네스] guard.py 오류로 막음: {type(e).__name__}: {e}\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
