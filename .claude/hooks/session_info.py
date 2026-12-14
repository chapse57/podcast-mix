"""SessionStart 훅: 창이 열릴 때 지금 폴더·브랜치·역할·시험 DB 를 한 줄로 보여 준다.

- 역할은 PARALLEL.md 의 '누가 어디서' 표들(회차마다 하나, 폴더·브랜치·시험 DB)과 '원래 폴더(`podcast-dev`, main)' 문장으로 정한다
- 폴더, 브랜치, 시험 DB 가 서로 다른 역할을 가리키면(또는 표에 없으면) 크게 경고한다
- 한 줄 정보와 경고는 harness.log 에도 남긴다
- 경고만 할 뿐 창을 막지는 않는다(폴더 밖 고치기는 guard.py 가 막는다)

표준 라이브러리만 쓴다.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness_common as hc  # noqa: E402

MAIN_RE = re.compile(r"원래 폴더\(`([^`]+)`,\s*([\w./-]+)\)와 시험 DB `(\w+)`")
ROW_KEYS = {"할 일": "job", "폴더": "folder", "브랜치": "branch", "시험 DB": "db"}


def _cell(text):
    return text.strip().strip("`").strip()


def parse_roles(text):
    """PARALLEL.md 에서 역할 목록: [{name, job, folder(폴더 이름만), branch, db}]."""
    roles = []
    m = MAIN_RE.search(text)
    if m:
        roles.append({"name": "진우", "job": "원래 폴더(합치기·실제 실행)", "folder": Path(m.group(1)).name,
                      "branch": m.group(2), "db": m.group(3)})
    agents, groups = None, []
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) > 1 and cells[0] == "" and all(cells[1:]):   # '| | 에이전트 1 | 에이전트 2 |' 머리줄. 회차마다 표 하나
            agents = [{"name": c} for c in cells[1:]]
            groups.append(agents)
            continue
        if agents is not None and cells and cells[0] in ROW_KEYS:
            for agent, v in zip(agents, cells[1:]):
                v = _cell(v)
                if ROW_KEYS[cells[0]] == "folder":
                    v = re.split(r"[\\/]", v)[-1]
                agent[ROW_KEYS[cells[0]]] = v
    roles += [a for g in groups for a in g if {"folder", "branch", "db"} <= a.keys()]
    return roles


def git_branch(root):
    try:
        r = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=root, capture_output=True,
                           text=True, timeout=20)
        return r.stdout.strip() or "?"
    except (OSError, subprocess.SubprocessError):
        return "?"


def local_test_db(root):
    """settings.local.json 의 env.PODCAST_TEST_DB (창 명령에 자동으로 붙는 값)."""
    try:
        s = json.loads((root / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
        return ((s.get("env") or {}).get("PODCAST_TEST_DB") or "").strip() or None
    except (OSError, ValueError):
        return None


def check(root, branch, env_db, local_db, roles, is_worktree):
    """(역할 이름, 쓸 시험 DB, 경고 목록)."""
    folder = root.name
    by_folder = next((r for r in roles if r["folder"].lower() == folder.lower()), None)
    by_branch = next((r for r in roles if r["branch"] == branch), None)
    db = env_db or local_db or (None if is_worktree else "podcast_test")
    warns = []
    if by_folder is None:
        warns.append(f"폴더 {folder} 는 PARALLEL.md 에 없는 폴더다 — 역할을 모른다")
    if by_branch is None:
        warns.append(f"브랜치 {branch} 는 PARALLEL.md 에 없는 브랜치다")
    if by_folder and by_branch and by_folder is not by_branch:
        warns.append(f"폴더는 {by_folder['name']}({by_folder['folder']}) 것인데 브랜치 {branch} 는 "
                     f"{by_branch['name']} 것이다 — 다른 사람 자리에서 열렸다")
    elif by_folder and by_branch is None:
        warns.append(f"{by_folder['name']} 폴더의 브랜치는 {by_folder['branch']} 이어야 한다")
    if env_db and local_db and env_db != local_db:
        warns.append(f"PODCAST_TEST_DB 가 둘이다: 환경 {env_db}, settings.local.json {local_db}")
    if db is None:
        warns.append("시험 DB 가 정해지지 않았다(worktree 에서는 시험이 시작하지 않는다). "
                     ".claude/settings.local.json 의 env.PODCAST_TEST_DB 를 정한다")
    elif by_folder and db != by_folder["db"]:
        warns.append(f"시험 DB {db} 는 {by_folder['name']} 것({by_folder['db']})이 아니다")
    role = f"{by_folder['name']}·{by_folder.get('job', '?')}" if by_folder else "모름"
    return role, db, warns


def build(event, env=None):
    env = os.environ if env is None else env
    root = Path(env.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or hc.ROOT)
    try:
        roles = parse_roles((root / "PARALLEL.md").read_text(encoding="utf-8"))
    except OSError:
        roles = []
    branch = git_branch(root)
    role, db, warns = check(root, branch, (env.get("PODCAST_TEST_DB") or "").strip() or None,
                            local_test_db(root), roles, (root / ".git").is_file())
    line = f"[하네스] 폴더 {root} | 브랜치 {branch} | 역할 {role} | 시험 DB {db or '없음'}"
    cwd = event.get("cwd")
    if cwd and Path(cwd).resolve() != root.resolve():
        warns.append(f"지금 위치 {cwd} 가 작업 폴더 {root} 와 다르다")
    return line, warns


def main():
    event = hc.read_input()
    line, warns = build(event)
    hc.log("창", event.get("source", "?"), line.replace("[하네스] ", ""))
    msg = line
    if warns:
        bar = "!" * 60
        msg = "\n".join([line, bar, "!!! 경고: 폴더·브랜치·역할이 맞지 않는다. 일을 시작하지 말고 진우에게 알린다 !!!"]
                        + [f"!!! - {w}" for w in warns] + [bar])
        for w in warns:
            hc.log("경고", "창", w)
    hc.emit({"systemMessage": msg,
             "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": msg}})
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001  창 열기는 막지 않되 알린다
        hc.log("경고", "훅오류", "session_info", type(e).__name__)
        sys.stderr.write(f"[하네스] session_info.py 오류: {type(e).__name__}: {e}\n")
        sys.exit(1)
