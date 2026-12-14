"""RAG 서비스(service/) 기록 자리를 만든다. 한 번만 돌리면 된다(다시 돌려도 같다). 진우가 실행한다.

- mix.service_runs 표: 서비스 ask() 한 번 = 한 줄 (PARALLEL.md 2회차 약속 b)
- mix.eval_runs 의 query_mode 에 'service' 허용 (ko, en, app, service). 서비스가 고른 답을 채점에 넣을 때
지우는 줄은 없다. eval_runs 는 앞뒤로 줄 수·내용 요약을 비교해 다르면 되돌린다.
mix 표는 public 표에 외래 키를 걸지 않는다(동기화가 막힘). episode_id 는 값만 적는다.

사용: .venv\\Scripts\\python migrate_service.py [--db podcast]
"""

import argparse
import sys

import mixdb

MODES = ("ko", "en", "app", "service")

DIGEST = """select count(*), md5(coalesce(string_agg(format('%s/%s/%s/%s/%s', run_id, rank, query_mode, episode_id,
                                                          similarity), ',' order by id), ''))
            from mix.eval_runs"""

SERVICE_RUNS_SQL = f"""
create table if not exists mix.service_runs (
    id             bigserial primary key,
    run_id         uuid not null unique,          -- ask() 한 번. eval_runs 에 넣을 때 같은 run_id 를 쓴다
    asked_at       timestamptz not null default now(),
    question       text not null,                 -- 받은 한국어 질문
    search_queries jsonb not null default '[]',   -- LLM 이 만든 영어 검색어 목록 ["...", ...]
    candidates     bigint[] not null default '{{}}', -- 검색 결과 episode_id (검색 순서). 고르기는 이 안에서만
    picks          jsonb not null default '[]',   -- [{{episode_id, channel, title, intro_ko, evidence:[...]}}]
    note           text,                          -- 좋은 후보가 limit 개보다 적을 때 안내 등. 없으면 null
    elapsed_ms     integer,
    model          text not null,                 -- LLM 모델 이름 (예: claude-haiku-5-5)
    input_tokens   integer,
    output_tokens  integer,
    search_model   text,                          -- 검색 임베딩 (예: e5)
    filter_version smallint,                      -- 거르기 판(textfilter.VERSION). 안 썼으면 null
    snapshot_id    bigint,                        -- 검색한 사본(mix.snapshots.id). DB 가 꺼져 있었으면 null
    error          text                           -- 실패 이유. 성공이면 null
);
create index if not exists service_runs_asked_at on mix.service_runs (asked_at);
grant select on mix.service_runs to {mixdb.READER_ROLE};
"""


def has_service_mode(conn):
    """eval_runs 가 query_mode 'service' 를 받는가."""
    row = conn.execute("""select pg_get_constraintdef(c.oid) from pg_constraint c
                          where c.conrelid = 'mix.eval_runs'::regclass
                            and c.conname = 'eval_runs_query_mode_check'""").fetchone()
    return row is not None and "'service'" in row[0]


def has_service_runs(conn):
    return conn.execute("select to_regclass('mix.service_runs')").fetchone()[0] is not None


def migrate(conn):
    """바꿨으면 True, 이미 되어 있으면 False. 앱 방식 이전(migrate_app_mode.py)이 먼저 되어 있어야 한다."""
    mixdb.ensure_schema(conn)
    if not mixdb.has_app_mode(conn):
        raise RuntimeError("eval_runs 가 아직 앱 방식 전 구조. migrate_app_mode.py 를 먼저 돌릴 것")
    if has_service_mode(conn) and has_service_runs(conn):
        return False
    modes = ", ".join(f"'{m}'" for m in MODES)
    with conn.transaction():
        before = conn.execute(DIGEST).fetchone()
        conn.execute(f"""
            alter table mix.eval_runs drop constraint if exists eval_runs_query_mode_check;
            alter table mix.eval_runs add constraint eval_runs_query_mode_check check (query_mode in ({modes}));
        """)
        conn.execute(SERVICE_RUNS_SQL)
        if conn.execute(DIGEST).fetchone() != before or not has_service_mode(conn) or not has_service_runs(conn):
            raise RuntimeError("eval_runs 가 달라짐 — 되돌림")
    return True


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="podcast")
    args = ap.parse_args(argv)
    with mixdb.connect(args.db) as conn:
        print("바꿈: mix.service_runs 표, eval_runs query_mode 에 service" if migrate(conn) else "이미 되어 있음")
    return 0


if __name__ == "__main__":
    sys.exit(main())
