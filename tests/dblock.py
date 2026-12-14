"""시험 DB 잠금: 같은 시험 DB 를 두 시험이 동시에 지우고 만들다 깨지는 것을 막는다.

- 잠금은 PostgreSQL advisory lock(이름표 잠금)이다. `postgres` DB 에 따로 연결 하나를 열어 그 연결로 건다.
  시험 DB 는 지워졌다 다시 생기므로 거기에 걸면 안 된다
- 프로세스가 살아 있는 동안 연결을 들고 있다. 시험이 끝나거나 죽으면 연결이 끊기고 서버가 잠금을 푼다
  (잠금 파일이 남는 일이 없다)
- 다른 시험이 쓰고 있으면 기다린다. PODCAST_TEST_LOCK_WAIT 초(기본 600)가 지나면
  "누가(폴더, pid, 언제 시작) 쓰고 있음"을 말하고 멈춘다(LockBusy)
- 누가 들고 있는지는 잠금 연결의 application_name(폴더|pid)과 backend_start(시작 시각)로 본다
- 기다림·멈춤·얻음은 .claude/harness.log 에 한 줄씩
"""

import os
import sys
import time
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / ".claude" / "hooks"))
import harness_common as hc  # noqa: E402

LOCK_CLASS = 7301               # advisory lock 첫 번호: 이 프로젝트 시험 DB 잠금
LOCK_DB = "postgres"            # 잠금 연결이 붙는 DB (지워지지 않는 곳)
APP_PREFIX = "testlock"
POLL = float(os.environ.get("PODCAST_TEST_LOCK_POLL", "2"))
MARK = "[시험DB잠금]"           # Stop 훅이 이 표시로 '잠금 때문에 못 돌림'을 알아본다

_held = {}       # 시험 DB 이름 -> 잠금 연결
_gave_up = {}    # 한 번 멈춘 DB 는 다음 시험 묶음에서 또 기다리지 않는다


class LockBusy(RuntimeError):
    pass


def wait_seconds():
    return float(os.environ.get("PODCAST_TEST_LOCK_WAIT", "600"))


def lock_key(db):
    return zlib.crc32(db.encode("utf-8")) & 0x7FFFFFFF


def app_name():
    return f"{APP_PREFIX}|{ROOT}|{os.getpid()}"[:63]


def _connect():
    import psycopg
    return psycopg.connect(host=os.environ.get("PGHOST", "127.0.0.1"), port=int(os.environ.get("PGPORT", "5435")),
                           dbname=LOCK_DB, user="podcast", autocommit=True, application_name=app_name(),
                           connect_timeout=10)


def holder(conn, db):
    """지금 이 DB 잠금을 쥔 연결: (폴더, pid, 시작 시각 문자열) 또는 None."""
    row = conn.execute(
        "select a.application_name, a.backend_start "
        "from pg_locks l join pg_stat_activity a on a.pid = l.pid "
        "where l.locktype = 'advisory' and l.granted and l.classid = %s::oid and l.objid = %s::oid "
        "and l.objsubid = 2 and l.database = (select oid from pg_database where datname = current_database())",
        (LOCK_CLASS, lock_key(db))).fetchone()
    if not row:
        return None
    parts = (row[0] or "").split("|")
    folder = parts[1] if len(parts) > 1 else (row[0] or "?")
    pid = parts[2] if len(parts) > 2 else "?"
    started = row[1].astimezone().strftime("%Y-%m-%d %H:%M:%S") if row[1] else "?"   # 이 PC 시각으로
    return folder, pid, started


def describe(who):
    if not who:
        return "누군가(방금 끝났을 수 있음)"
    folder, pid, started = who
    return f"{folder} (pid {pid}, {started} 시작)"


def acquire(db, wait=None, out=None):
    """시험 DB 잠금을 얻는다. 이미 이 프로세스가 쥐고 있으면 그대로. 못 얻으면 LockBusy."""
    if db in _held:
        return _held[db]
    if db in _gave_up:
        raise LockBusy(_gave_up[db])
    out = out or sys.stderr
    wait = wait_seconds() if wait is None else wait
    conn = _connect()
    start = time.monotonic()
    announced = None
    while True:
        if conn.execute("select pg_try_advisory_lock(%s, %s)", (LOCK_CLASS, lock_key(db))).fetchone()[0]:
            break
        who = describe(holder(conn, db))
        waited = time.monotonic() - start
        if announced is None:
            announced = who
            out.write(f"{MARK} 시험 DB {db} 를 {who} 이 쓰고 있음 - 지우지 않고 기다림(최대 {wait:.0f}초)\n")
            out.flush()
            hc.log("잠금", "기다림", db, f"쓰는 중: {who}", f"나: {ROOT} pid {os.getpid()}")
        if waited >= wait:
            conn.close()
            msg = (f"{MARK} 시험 DB {db} 를 {who} 이 쓰고 있음. {waited:.0f}초 기다렸지만 안 끝나 멈춤 "
                   f"- DB 를 지우지 않았다. 그 시험이 끝난 뒤 다시 돌리거나 다른 시험 DB(PODCAST_TEST_DB)를 쓴다")
            hc.log("잠금", "멈춤", db, f"쓰는 중: {who}", f"{waited:.0f}초 기다림", f"나: {ROOT} pid {os.getpid()}")
            _gave_up[db] = msg
            raise LockBusy(msg)
        time.sleep(POLL)
    if announced is not None:
        waited = time.monotonic() - start
        out.write(f"{MARK} 시험 DB {db} 잠금 얻음({waited:.0f}초 기다림)\n")
        out.flush()
        hc.log("잠금", "얻음", db, f"{waited:.0f}초 기다림", f"나: {ROOT} pid {os.getpid()}")
    _held[db] = conn
    return conn


def release(db):
    conn = _held.pop(db, None)
    if conn is not None:
        try:
            conn.close()   # 연결이 끊기면 서버가 잠금을 푼다
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    # 시험·시연용: `python -m tests.dblock <DB> [초]` 로 잠금을 쥐고 표준 입력이 닫히거나 시간이 다 될 때까지 기다린다
    name = sys.argv[1]
    hold = float(sys.argv[2]) if len(sys.argv) > 2 else 3600
    acquire(name)
    print("HELD", flush=True)
    import threading
    t = threading.Thread(target=sys.stdin.read, daemon=True)
    t.start()
    t.join(hold)
