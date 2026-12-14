"""Stop 훅: Claude 가 일을 끝내려 하면 시험을 돌리고, 실패하면 끝내지 못하게 한다.

- 묶음: HARNESS_TESTS=fast(기본, 빠른 시험) 또는 full(전체 `python -m unittest`)
- 마지막으로 통과한 뒤 폴더 내용이 그대로면(git 트리 해시 비교) 다시 돌리지 않는다
- 실패하면 {"decision": "block"} 으로 끝내기를 막고, 실패 줄을 Claude 에게 돌려준다
- 같은 세션에서 연달아 HARNESS_MAX_BLOCKS 번(기본 3) 막은 뒤에는 멈추게 두되, 화면과 기록에
  "시험 실패한 채 멈춤 — 완료 아님"을 남긴다(고칠 수 없는 실패로 끝없이 도는 것을 막으려고)
- 결과는 harness.log 에 한 줄씩
- 시험 DB 는 전용(podcast_test_stop). Claude 가 백그라운드로 돌리는 전체 시험과 겹쳐 깨지지 않게.
  전체 시험을 손으로 돌릴 때는 PODCAST_TEST_DB=podcast_test_full
- 시험 DB 잠금(tests/dblock.py)을 다른 시험과 똑같이 따른다. 다른 시험이 같은 DB 를 쓰고 있어
  기다리다 멈췄으면 '코드 실패'가 아니라 '잠금 때문에 시험 못 함'으로 알리고 끝내기를 막는다
"""

import hashlib
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness_common as hc  # noqa: E402

# 빠른 시험 묶음: 모델을 띄우지 않는 것. 전체는 HARNESS_TESTS=full
FAST_TESTS = [
    "tests.test_dblock",
    "tests.test_hooks",
    "tests.test_pgtest",
    "tests.test_remote_script",
    "tests.test_sync",
]
EXCLUDE_FROM_FINGERPRINT = ["parallel-log"]   # 진행 기록은 시험과 상관없다
TIMEOUT = int(os.environ.get("HARNESS_TEST_TIMEOUT", "1500"))
MAX_BLOCKS = int(os.environ.get("HARNESS_MAX_BLOCKS", "3"))
LOCK_MARK = "[시험DB잠금]"   # tests/dblock.py MARK 와 같아야 한다


def python_exe():
    for rel in (".venv/Scripts/python.exe", ".venv/bin/python"):
        p = hc.ROOT / rel
        if p.exists():
            return str(p)
    return sys.executable


def fingerprint():
    """HEAD 와 상관없이 지금 폴더 내용(무시 파일 빼고) 전체의 git 트리 해시. 실패하면 None."""
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        spec = ["--", "."] + [f":(exclude){p}" for p in EXCLUDE_FROM_FINGERPRINT]
        try:
            subprocess.run(["git", "add", "-A"] + spec, cwd=hc.ROOT, env=env, check=True,
                           capture_output=True, timeout=60)
            r = subprocess.run(["git", "write-tree"], cwd=hc.ROOT, env=env, check=True,
                               capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return None
    return r.stdout.strip() or None


def suite():
    mode = os.environ.get("HARNESS_TESTS", "fast").strip().lower()
    return ("full", []) if mode == "full" else ("fast", list(FAST_TESTS))


def stop_test_db(env=None):
    """끝낼 때 시험 전용 DB. Claude 가 따로 돌리는 시험(podcast_test, podcast_test_full …)과 같은 DB 를 쓰면
    서로 지우고 만들다 깨진다. 원래 폴더는 podcast_test_stop, worktree 는 자기 시험 DB 이름 + _stop."""
    env = os.environ if env is None else env
    base = (env.get("PODCAST_TEST_DB") or "").strip() or "podcast_test"
    return base if base.endswith("_stop") else base + "_stop"


def run_tests(modules):
    start = time.monotonic()
    try:
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PODCAST_TEST_DB=stop_test_db())
        r = subprocess.run([python_exe(), "-m", "unittest"] + modules, cwd=hc.ROOT, capture_output=True,
                           timeout=TIMEOUT, env=env)
        out = (r.stdout + r.stderr).decode("utf-8", errors="replace")
        rc = r.returncode
    except subprocess.TimeoutExpired:
        out, rc = f"시간 초과({TIMEOUT}초)", -1
    return rc, out, time.monotonic() - start


def lock_reason(out):
    """잠금 때문에 멈췄으면 그 줄(누가 쓰고 있는지)을, 아니면 None."""
    lines = [ln.strip() for ln in out.splitlines() if LOCK_MARK in ln and "멈춤" in ln]
    if not lines:
        return None
    line = lines[-1]
    return line[line.index(LOCK_MARK):]


def summary(out):
    ran = re.findall(r"Ran (\d+) tests? in", out)
    tail = [ln for ln in out.strip().splitlines() if ln.strip()][-1:] or ["(출력 없음)"]
    return f"{ran[-1] if ran else '?'}개, {tail[0].strip()}"


def main():
    event = hc.read_input()
    session = event.get("session_id", "?")
    state = hc.load_state()
    name, modules = suite()
    fp = fingerprint()

    passed = state.get("passed") or {}
    if fp and passed.get("fp") == fp and passed.get("suite") in (name, "full"):   # full 통과는 fast 도 덮는다
        hc.log("시험", "생략", name, "마지막 통과 뒤 바뀐 파일 없음")
        hc.emit({"systemMessage": f"[하네스] 바뀐 파일 없음 — 시험 생략(마지막 통과: {state.get('passed_at', '?')})"})
        return 0

    rc, out, secs = run_tests(modules)
    blocks = state.setdefault("blocks", {})
    if rc == 0:
        state["passed"] = {"fp": fp, "suite": name}
        state["passed_at"] = time.strftime("%Y-%m-%d %H:%M")
        blocks.pop(session, None)
        hc.save_state(state)
        hc.log("시험", "통과", name, summary(out), f"{secs:.0f}초")
        hc.emit({"systemMessage": f"[하네스] 시험 통과({name}): {summary(out)}, {secs:.0f}초"})
        return 0

    n = blocks.get(session, 0) + 1
    tail = "\n".join(out.strip().splitlines()[-40:])
    locked = lock_reason(out)
    if n > MAX_BLOCKS:
        blocks.pop(session, None)
        hc.save_state(state)
        hc.log("시험", "실패·멈춤허용", name, summary(out), f"{MAX_BLOCKS}번 막은 뒤")
        hc.emit({"systemMessage": f"[하네스] 시험 실패한 채 멈춤 — 완료 아님 ({name}: {summary(out)}). "
                                  f"{MAX_BLOCKS}번 고치게 했지만 실패가 남았다"})
        return 0
    blocks[session] = n
    hc.save_state(state)
    if locked:
        hc.log("시험", "잠금·막음", name, locked, f"{n}/{MAX_BLOCKS}번째")
        hc.emit({
            "decision": "block",
            "reason": (f"[하네스] 시험 못 함 — 다른 시험이 시험 DB 를 쓰고 있다({n}/{MAX_BLOCKS}번째로 막음). "
                       f"코드 실패가 아니다. DB 를 지우지 않았다. 그 시험이 끝난 뒤 다시 끝내거나, 진우에게 보고하라.\n"
                       f"{locked}"),
            "systemMessage": f"[하네스] 시험 DB 잠금으로 시험 못 함 — 끝내기 막음: {locked}",
        })
        return 0
    hc.log("시험", "실패·막음", name, summary(out), f"{n}/{MAX_BLOCKS}번째")
    hc.emit({
        "decision": "block",
        "reason": (f"[하네스] 시험 실패({name}, {n}/{MAX_BLOCKS}번째로 막음). 고친 뒤 끝내라. "
                   f"고칠 수 없으면 무엇이 왜 실패하는지 진우에게 보고하라.\n{tail}"),
        "systemMessage": f"[하네스] 시험 실패 — 끝내기 막음({name}: {summary(out)})",
    })
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001  훅이 죽으면 시험 없이 끝나는 것이니 막는다
        hc.log("시험", "훅오류", type(e).__name__)
        sys.stderr.write(f"[하네스] stop_tests.py 오류: {type(e).__name__}: {e}\n")
        sys.exit(2)
