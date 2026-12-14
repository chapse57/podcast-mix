"""근거 검사 판정 표 mix.grounding_judgments 를 만든다. 한 번만 돌리면 된다(다시 돌려도 같다). 진우가 실행한다.

서비스 답(mix.service_runs.picks)의 한국어 소개가 쇼노트에 없는 말을 지어냈는지 판정한 것을 남긴다(grounding.py).
판정 단위는 (run_id, episode_id, 판정자). 소개는 실행마다 다르므로 질문 번호가 아니라 실행 단위다.
새 표만 만든다. 있는 표·줄은 건드리지 않는다.
mix 표는 public 표에 외래 키를 걸지 않는다(동기화가 막힘). service_runs 에도 걸지 않는다(값만 적는다).

사용: .venv\\Scripts\\python migrate_grounding.py [--db podcast]
"""

import argparse
import sys

import mixdb

GROUNDING_SQL = f"""
create table if not exists mix.grounding_judgments (
    run_id     uuid   not null,                 -- mix.service_runs.run_id
    episode_id bigint not null,                 -- 그 실행의 picks 중 하나
    judge      text   not null default 'claude' check (judge in ('jinwoo', 'claude')),
    made_up    boolean not null,                -- 소개에 쇼노트에 없는 말을 지어냈는가
    basis      text   not null check (basis <> ''),  -- 판정 근거 문장: 지어냈으면 그 소개 구절, 아니면 뒷받침하는 쇼노트 문장
    note       text   not null check (note <> ''),   -- 판정 이유 한 줄
    intro_ko   text   not null,                 -- 판정한 소개 (원문 그대로 남김)
    judged_at  timestamptz not null default now(),
    primary key (run_id, episode_id, judge)
);
grant select on mix.grounding_judgments to {mixdb.READER_ROLE};
"""


def has_grounding(conn):
    return conn.execute("select to_regclass('mix.grounding_judgments')").fetchone()[0] is not None


def migrate(conn):
    """만들었으면 True, 이미 있으면 False."""
    mixdb.ensure_schema(conn)
    if has_grounding(conn):
        return False
    with conn.transaction():
        conn.execute(GROUNDING_SQL)
    return True


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="podcast")
    args = ap.parse_args(argv)
    with mixdb.connect(args.db) as conn:
        print("만듦: mix.grounding_judgments" if migrate(conn) else "이미 되어 있음")
    return 0


if __name__ == "__main__":
    sys.exit(main())
