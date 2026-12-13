"""서버 운영 DB를 PC DB의 public 스키마로 옮긴다.

순서: 서버에서 덤프(원격 스크립트) → scp로 받기 → 크기·md5 비교 → PC public만 교체
→ 표마다 행 수 비교 → mix.snapshots 에 기록.

사용: python sync_from_server.py [--config sync.conf]
마지막 줄은 `== 동기화 합격 (snapshot <id>) ==` 또는 `== 실패: <이유> ==`, 종료 코드 0/1.
Python 3.10, 표준 라이브러리만 쓴다.
"""

import argparse
import configparser
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent

COUNT_SQL = (
    "select table_name, (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from public.%I', "
    "table_name), false, true, '')))[1]::text::bigint from information_schema.tables "
    "where table_schema='public' and table_type='BASE TABLE' order by 1"
)

# mixdb.py 도 이 정의를 쓴다
SNAPSHOTS_DDL = """
create schema if not exists mix;
create table if not exists mix.snapshots (
    id            bigserial primary key,
    synced_at     timestamptz not null default now(),
    dump_file     text not null,
    md5           text not null,
    bytes         bigint not null,
    server_counts jsonb not null
);
"""

SNAPSHOT_SQL = SNAPSHOTS_DDL + """
insert into mix.snapshots (dump_file, md5, bytes, server_counts)
values (:'dump_file', :'md5', :'bytes'::bigint, :'counts'::jsonb)
returning id;
"""


class SyncError(Exception):
    pass


@dataclass
class Config:
    ssh_host: str
    ssh_key: str
    remote_script: str
    compose_file: str
    server_db_user: str
    server_db_name: str
    container: str
    db_user: str
    db_name: str
    dump_dir: Path


@dataclass
class RemoteResult:
    counts: dict
    file: str
    size: int
    md5: str


def load_config(path):
    cp = configparser.ConfigParser(interpolation=None)
    if not cp.read(path, encoding="utf-8"):
        raise SyncError(f"설정 파일이 없음: {path}")
    try:
        s, p = cp["server"], cp["pc"]
        dump_dir = Path(p.get("dump_dir", "dump"))
        if not dump_dir.is_absolute():
            dump_dir = Path(path).resolve().parent / dump_dir
        return Config(
            ssh_host=s["host"],
            ssh_key=os.path.expandvars(os.path.expanduser(s["key"])),
            remote_script=s.get("remote_script", "~/devcopy_dump.sh"),
            compose_file=s["compose_file"],
            server_db_user=s.get("db_user", "podcast"),
            server_db_name=s.get("db_name", "podcast"),
            container=p.get("container", "podcast-dev-db"),
            db_user=p.get("db_user", "podcast"),
            db_name=p.get("db_name", "podcast"),
            dump_dir=dump_dir,
        )
    except KeyError as e:
        raise SyncError(f"설정 파일에 {e} 항목이 없음") from None


# ---------- 서버 쪽 ----------

def run_remote(cfg):
    """원격 스크립트를 `ssh -t` 로 돌린다. 출력은 화면에 그대로 보여 주면서(sudo 비밀번호 입력용) 모아서 돌려준다."""
    remote_cmd = " ".join(
        ["bash", cfg.remote_script]  # ~ 는 서버 셸이 풀도록 따옴표 없이 둔다
        + [shlex.quote(x) for x in (cfg.compose_file, cfg.server_db_user, cfg.server_db_name)]
    )
    cmd = ["ssh", "-t", "-i", cfg.ssh_key, cfg.ssh_host, remote_cmd]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    chunks = []
    fd = proc.stdout.fileno()
    while True:
        # 줄 단위로 읽으면 줄바꿈 없는 sudo 프롬프트가 안 보이므로 조각 단위로 읽는다
        data = os.read(fd, 4096)
        if not data:
            break
        chunks.append(data)
        sys.stdout.write(data.decode("utf-8", "replace"))
        sys.stdout.flush()
    return proc.wait(), b"".join(chunks).decode("utf-8", "replace")


LINE_RE = re.compile(r"^(COUNT|FILE|BYTES|MD5|ERROR)\s+(.*)$")


def parse_remote_output(text):
    """원격 출력에서 기계가 읽을 줄만 뽑는다. `ssh -t` 는 줄 끝이 \\r\\n 이다."""
    counts, fields, errors = {}, {}, []
    for raw in re.split(r"\r?\n|\r", text):
        m = LINE_RE.match(raw.strip())
        if not m:
            continue
        key, rest = m.group(1), m.group(2).strip()
        if key == "COUNT":
            parts = rest.split()
            if len(parts) != 2 or not parts[1].isdigit():
                raise SyncError(f"COUNT 줄을 읽을 수 없음: {raw!r}")
            counts[parts[0]] = int(parts[1])
        elif key == "ERROR":
            errors.append(rest)
        else:
            fields[key] = rest
    if errors:
        raise SyncError("서버: " + "; ".join(errors))
    missing = [k for k in ("FILE", "BYTES", "MD5") if k not in fields]
    if missing:
        raise SyncError(f"원격 출력에 {', '.join(missing)} 줄이 없음")
    if not counts:
        raise SyncError("원격 출력에 COUNT 줄이 없음")
    if not fields["BYTES"].isdigit():
        raise SyncError(f"BYTES 값이 숫자가 아님: {fields['BYTES']!r}")
    if not re.fullmatch(r"[0-9a-f]{32}", fields["MD5"]):
        raise SyncError(f"MD5 값이 이상함: {fields['MD5']!r}")
    name = fields["FILE"].rsplit("/", 1)[-1]
    if not re.fullmatch(r"[A-Za-z0-9._-]+\.dump", name):
        raise SyncError(f"FILE 이름이 이상함: {fields['FILE']!r}")
    return RemoteResult(counts=counts, file=fields["FILE"], size=int(fields["BYTES"]), md5=fields["MD5"])


def fetch_dump(cfg, remote):
    """scp 로 dump\\ 에 받는다. 바이너리라 파이프가 아니라 파일로 받는다."""
    local = cfg.dump_dir / remote.file.rsplit("/", 1)[-1]
    cfg.dump_dir.mkdir(parents=True, exist_ok=True)
    # 로컬 경로를 상대 경로로 줘서 'C:' 가 호스트 이름으로 읽히는 일을 피한다
    r = subprocess.run(
        ["scp", "-i", cfg.ssh_key, f"{cfg.ssh_host}:{remote.file}", local.name],
        cwd=cfg.dump_dir,
    )
    if r.returncode != 0:
        raise SyncError(f"scp 실패 (종료 코드 {r.returncode})")
    return local


def verify_file(path, size, md5):
    actual_size = path.stat().st_size
    if actual_size != size:
        raise SyncError(f"크기가 다름: 서버 {size}, PC {actual_size}")
    h = hashlib.md5()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    if h.hexdigest() != md5:
        raise SyncError(f"md5가 다름: 서버 {md5}, PC {h.hexdigest()}")


# ---------- PC 쪽 ----------

def psql(cfg, sql, variables=None):
    cmd = ["docker", "exec", "-i", cfg.container, "psql", "-U", cfg.db_user, "-d", cfg.db_name,
           "-X", "-q", "-v", "ON_ERROR_STOP=1", "-At", "-F", "\t"]
    for k, v in (variables or {}).items():
        cmd += ["-v", f"{k}={v}"]
    r = subprocess.run(cmd, input=sql, capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise SyncError(f"psql 실패: {r.stderr.strip()}")
    return r.stdout


def pc_counts(cfg):
    counts = {}
    for line in psql(cfg, COUNT_SQL).splitlines():
        if line.strip():
            table, rows = line.split("\t")
            counts[table] = int(rows)
    return counts


def pc_restore(cfg, local):
    """PC public 만 바꾼다. 한 트랜잭션이라 도중에 실패하면 이전 그대로 남는다."""
    cmd = ["docker", "exec", cfg.container, "pg_restore", "-U", cfg.db_user, "-d", cfg.db_name,
           "-n", "public", "--clean", "--if-exists", "--no-owner", "--no-privileges",
           "--single-transaction", "--exit-on-error", f"/dump/{local.name}"]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        print(r.stderr.rstrip())  # 자세한 내용은 위에, 마지막 줄에는 첫 오류만
        errors = [l.strip() for l in r.stderr.splitlines() if "error:" in l] or [f"종료 코드 {r.returncode}"]
        raise SyncError(f"PC 복원 실패 (PC public은 이전 그대로): {errors[0]}")


def compare_counts(server, pc):
    diffs = []
    for t in sorted(set(server) | set(pc)):
        if server.get(t) != pc.get(t):
            diffs.append(f"{t} 서버={server.get(t, '없음')} PC={pc.get(t, '없음')}")
    if diffs:
        raise SyncError("행 수가 다름: " + ", ".join(diffs))


def record_snapshot(cfg, remote, local):
    out = psql(cfg, SNAPSHOT_SQL, {
        "dump_file": local.name,
        "md5": remote.md5,
        "bytes": str(remote.size),
        "counts": json.dumps(remote.counts, sort_keys=True),
    })
    return int(out.strip().splitlines()[-1])


def sync(cfg, runner=run_remote, fetcher=fetch_dump, log=print):
    log("[1/6] 서버에서 덤프 뜨기 (sudo 비밀번호를 물으면 입력)")
    rc, output = runner(cfg)
    try:
        remote = parse_remote_output(output)
    except SyncError as e:
        # 서버가 ERROR 줄로 이유를 남겼으면 그 이유를, 아니면 종료 코드를 보여 준다
        if rc != 0 and not str(e).startswith("서버:"):
            raise SyncError(f"원격 스크립트 실패 (종료 코드 {rc})") from None
        raise
    if rc != 0:
        raise SyncError(f"원격 스크립트 실패 (종료 코드 {rc})")
    log(f"      서버 덤프 {remote.file} ({remote.size} bytes), 표 {len(remote.counts)}개")

    # 서버에 없는 표가 PC public 에 있으면 --clean 으로 안 지워져 행 수 비교가 실패한다. 복원 전에 막는다
    extra = sorted(set(pc_counts(cfg)) - set(remote.counts))
    if extra:
        raise SyncError(f"PC public에 서버에 없는 표가 있음: {', '.join(extra)}. 확인 후 지우고 다시 돌릴 것")

    log("[2/6] PC로 받기")
    local = fetcher(cfg, remote)

    log("[3/6] 크기·md5 비교")
    try:
        verify_file(local, remote.size, remote.md5)
    except SyncError:
        local.unlink(missing_ok=True)
        raise

    log(f"[4/6] PC DB({cfg.db_name}) public 교체")
    pc_restore(cfg, local)

    log("[5/6] 행 수 비교")
    compare_counts(remote.counts, pc_counts(cfg))

    log("[6/6] mix.snapshots 기록")
    return record_snapshot(cfg, remote, local)


def one_line(e):
    return " / ".join(l.strip() for l in str(e).splitlines() if l.strip())


def main(argv=None, runner=run_remote, fetcher=fetch_dump):
    ap = argparse.ArgumentParser(description="서버 DB → PC DB(public) 동기화")
    ap.add_argument("--config", default=str(HERE / "sync.conf"))
    args = ap.parse_args(argv)
    try:
        cfg = load_config(args.config)
        snap_id = sync(cfg, runner=runner, fetcher=fetcher)
    except SyncError as e:
        print(f"== 실패: {one_line(e)} ==")
        return 1
    except Exception as e:  # docker·ssh 가 없거나 하는 뜻밖의 오류도 마지막 줄 형식은 지킨다
        print(f"== 실패: {type(e).__name__}: {one_line(e)} ==")
        return 1
    print(f"== 동기화 합격 (snapshot {snap_id}) ==")
    return 0


if __name__ == "__main__":
    sys.exit(main())
