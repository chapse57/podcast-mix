"""시험 공용 도구: 시험 DB 준비, 가짜 덤프, 가짜 서버.

가짜 덤프는 PC `podcast` DB에서 뜬다(읽기만). 복원·쓰기는 시험 DB(기본 `podcast_test`)에서만 한다.
시험 DB 이름은 환경 변수 PODCAST_TEST_DB 로 바꿀 수 있다(병렬 작업용, PARALLEL.md).
덤프 파일 이름 앞에는 시험 DB 이름을 붙여, 같은 dump 폴더를 써도 서로 겹치지 않게 한다.
시험 DB 에 손대기 전에 그 이름으로 잠금을 건다(tests/dblock.py). 다른 시험이 쓰고 있으면 지우지 않고 기다린다.
"""

import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import sync_from_server as s  # noqa: E402
from tests import dblock  # noqa: E402

CONTAINER = "podcast-dev-db"
SOURCE_DB = "podcast"      # 가짜 덤프를 뜨는 곳 (읽기만)
DEFAULT_TEST_DB = "podcast_test"
TEST_DB = os.environ.get("PODCAST_TEST_DB", "").strip() or DEFAULT_TEST_DB   # 복원 시험은 여기서만
# podcast 를 덮어쓰지 않게: podcast_test 또는 podcast_test_<소문자·숫자·_> 만 받는다
if not re.fullmatch(r"podcast_test(_[a-z0-9_]+)?", TEST_DB) or TEST_DB == SOURCE_DB:
    raise RuntimeError(f"PODCAST_TEST_DB 이름이 이상함: {TEST_DB!r} (podcast_test 또는 podcast_test_xxx)")
# git worktree 에서는 .git 이 파일이다. 거기서 기본값을 쓰면 원래 폴더 시험과 같은 DB 를 덮어쓰게 되니 막는다
if (ROOT / ".git").is_file() and TEST_DB == DEFAULT_TEST_DB:
    raise RuntimeError("worktree 에서는 PODCAST_TEST_DB 를 자기 시험 DB 로 정해야 함 (PARALLEL.md)")
DUMP_DIR = ROOT / "dump"   # 컨테이너가 /dump 로 보는 폴더. worktree 에서는 원래 폴더 dump 로 잇는다


def dump_name(name):
    """시험 덤프 파일 이름. 시험 DB 마다 앞머리가 달라 병렬로 돌려도 안 겹친다(glob 무늬에도 쓴다)."""
    return f"{TEST_DB}-{name}"


def docker_psql(sql, db, user="podcast"):
    assert db != SOURCE_DB or sql.lstrip().lower().startswith("select"), "podcast DB에는 읽기만"
    r = subprocess.run(
        ["docker", "exec", "-i", CONTAINER, "psql", "-U", user, "-d", db, "-X", "-q",
         "-v", "ON_ERROR_STOP=1", "-At", "-F", "\t"],
        input=sql, capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise RuntimeError(f"psql({db}, {user}) 실패: {r.stderr}")
    return r.stdout


def counts_of(db):
    rows = docker_psql(s.COUNT_SQL, db).split("\n")
    return {t: int(n) for t, n in (line.split("\t") for line in rows if line)}


def md5_of(path):
    return hashlib.md5(path.read_bytes()).hexdigest()


def check_container():
    r = subprocess.run(["docker", "exec", CONTAINER, "pg_isready", "-U", "podcast"], capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"컨테이너 {CONTAINER} 가 안 떠 있음. `docker compose up -d` 먼저")


def make_src_dump(path):
    """PC podcast DB에서 가짜 덤프를 뜬다. 바이너리라 파이프 대신 바이트로 받아 파일에 쓴다. 바이트를 돌려준다."""
    # 덤프 파일 이름도 시험 DB 이름을 따르니, 같은 DB 를 쓰는 다른 시험의 덤프를 덮어쓰거나 지우지 않게 여기서부터 잠근다
    dblock.acquire(TEST_DB)
    r = subprocess.run(["docker", "exec", CONTAINER, "pg_dump", "-U", "podcast", "-d", SOURCE_DB, "-Fc"],
                       capture_output=True, check=True)
    path.write_bytes(r.stdout)
    return r.stdout


def write_test_conf(path):
    dblock.acquire(TEST_DB)   # 이 설정으로 시험 DB 에 쓰기 전에 잠금
    path.write_text(
        "[server]\nhost = fake@example.invalid\nkey = none\ncompose_file = /x/compose.yaml\n"
        f"[pc]\ncontainer = {CONTAINER}\ndb_user = podcast\ndb_name = {TEST_DB}\ndump_dir = {DUMP_DIR}\n",
        encoding="utf-8")
    cfg = s.load_config(path)
    assert cfg.db_name == TEST_DB  # podcast 를 덮어쓰지 않게
    return cfg


def reset_test_db(cfg, src_dump):
    """시험 DB 를 새로 만들고 가짜 덤프의 public 을 넣는다."""
    assert cfg.db_name == TEST_DB
    dblock.acquire(TEST_DB)   # 다른 시험이 이 DB 를 쓰고 있으면 지우지 않고 기다린다
    docker_psql(f"select pg_terminate_backend(pid) from pg_stat_activity where datname = '{TEST_DB}';"
                f"drop database if exists {TEST_DB};", "postgres")
    docker_psql(f"create database {TEST_DB} owner podcast;", "postgres")
    # podcast DB 와 같은 기본 권한: podcast 가 만드는 public 표는 podcast_reader 가 읽는다
    docker_psql("alter default privileges for role podcast in schema public "
                "grant select on tables to podcast_reader;", TEST_DB)
    s.pc_restore(cfg, src_dump)


def fresh_mix_db(conf_path, src_dump, server_counts, sync_name):
    """시험 DB 를 새로 만들고 가짜 동기화(snapshot 1) + mix 스키마까지. psycopg 연결을 돌려준다."""
    import contextlib
    import io

    import mixdb
    cfg = write_test_conf(conf_path)
    reset_test_db(cfg, src_dump)
    fake = FakeServer.normal(sync_name, src_dump, server_counts)
    with contextlib.redirect_stdout(io.StringIO()):
        assert s.main(["--config", str(conf_path)], runner=fake.runner, fetcher=fake.fetcher) == 0
    conn = mixdb.connect(TEST_DB)
    assert conn.info.dbname == TEST_DB
    mixdb.ensure_schema(conn)
    return conn


def fake_output(name, size, md5, counts, newline="\r\n"):
    """원격 스크립트가 `ssh -t` 로 내보내는 모양 그대로 (sudo 프롬프트 + \\r\\n)."""
    lines = ["[sudo] password for jinnu: ", "아무 안내 문구"]
    lines += [f"COUNT {t} {n}" for t, n in counts.items()]
    lines += [f"FILE /home/jinnu/devcopy/{name}", f"BYTES {size}", f"MD5 {md5}"]
    return newline.join(lines) + newline


class FakeServer:
    """가짜 원격 실행기와 가짜 scp. fetch 가 불렸는지도 기록한다."""

    def __init__(self, rc, output, source):
        self.rc, self.output, self.source = rc, output, source
        self.fetched = False

    @classmethod
    def normal(cls, name, src_dump, counts):
        return cls(0, fake_output(name, src_dump.stat().st_size, md5_of(src_dump), counts), src_dump)

    def runner(self, cfg):
        return self.rc, self.output

    def fetcher(self, cfg, remote):
        self.fetched = True
        local = cfg.dump_dir / remote.file.rsplit("/", 1)[-1]
        shutil.copyfile(self.source, local)
        return local
