"""병렬 작업용 worktree 하나를 만든다. 진우가 원래 폴더(podcast-dev, main)에서 실행한다.

이름 하나(예: service)를 받아:
  1) git worktree add ..\\podcast-dev-<이름> -b agent-<이름>   (지금 main 에서 갈라짐)
  2) 그 안에 .venv·.hf-cache·dump 를 원래 폴더로 잇는 연결(디렉터리 junction)
  3) .claude\\settings.local.json 에 {"env": {"PODCAST_TEST_DB": "podcast_test_<이름>"}}
이미 있는 폴더·브랜치는 건드리지 않고 멈춘다. 연결·설정은 이미 맞으면 그대로 둔다.
지울 때는 PARALLEL.md 'worktree를 지울 때' 순서대로(연결 먼저).

사용: .venv\\Scripts\\python new_worktree.py service [--base main]
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LINKS = (".venv", ".hf-cache", "dump")
NAME_RE = re.compile(r"[a-z][a-z0-9_]*")


def names(name, root=ROOT):
    """(폴더, 브랜치, 시험 DB)."""
    if not NAME_RE.fullmatch(name):
        raise SystemExit(f"이름은 영어 소문자로 시작하고 소문자·숫자·_ 만: {name!r}")
    return root.parent / f"{root.name}-{name}", f"agent-{name}", f"podcast_test_{name}"


def git(root, *args, check=True):
    r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8")
    if check and r.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} 실패: {r.stderr.strip()}")
    return r


def is_junction(path):
    try:
        return bool(os.readlink(path))       # junction·심볼릭 링크만 읽힌다
    except (OSError, ValueError):
        return False


def link(src, dst):
    """dst 에 src 를 가리키는 junction. 이미 같은 곳을 가리키면 그대로."""
    if is_junction(dst):
        if Path(os.path.realpath(dst)) == Path(os.path.realpath(src)):
            return "있음"
        raise SystemExit(f"{dst} 가 다른 곳({os.readlink(dst)})을 가리킨다. 손대지 않고 멈춘다")
    if dst.exists():
        raise SystemExit(f"{dst} 가 연결이 아닌 진짜 폴더·파일로 있다. 손대지 않고 멈춘다")
    if not src.is_dir():
        raise SystemExit(f"원래 폴더에 {src} 가 없다")
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(dst), str(src)], capture_output=True)
    if r.returncode != 0 or not is_junction(dst):
        raise SystemExit(f"연결 만들기 실패: {dst} → {src}")
    return "만듦"


def write_settings(folder, db):
    path = folder / ".claude" / "settings.local.json"
    data = {}
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        old = (data.get("env") or {}).get("PODCAST_TEST_DB")
        if old and old != db:
            raise SystemExit(f"{path} 의 PODCAST_TEST_DB 가 이미 {old}. 손대지 않고 멈춘다")
    data.setdefault("env", {})["PODCAST_TEST_DB"] = db
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def create(name, root=ROOT, base="main", out=print):
    folder, branch, db = names(name, root)
    if folder.exists():
        raise SystemExit(f"{folder} 가 이미 있다. 손대지 않고 멈춘다")
    if git(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0:
        raise SystemExit(f"브랜치 {branch} 가 이미 있다. 손대지 않고 멈춘다")
    if git(root, "status", "--porcelain").stdout.strip():
        out(f"주의: 원래 폴더에 커밋 안 된 변경이 있다. worktree 에는 {base} 의 커밋만 들어간다")
    git(root, "worktree", "add", str(folder), "-b", branch, base)
    for d in LINKS:
        out(f"연결 {d}: {link(root / d, folder / d)}")
    write_settings(folder, db)
    out(f"만듦: {folder} (브랜치 {branch}, 시험 DB {db})")
    out(f"창 열기: cd {folder} 한 뒤 claude")
    return folder, branch, db


def main(argv=None):
    ap = argparse.ArgumentParser(description="병렬 작업용 worktree 만들기")
    ap.add_argument("name", help="예: service → ..\\podcast-dev-service, agent-service, podcast_test_service")
    ap.add_argument("--base", default="main", help="갈라질 브랜치 (기본 main)")
    args = ap.parse_args(argv)
    create(args.name, base=args.base)
    return 0


if __name__ == "__main__":
    sys.exit(main())
