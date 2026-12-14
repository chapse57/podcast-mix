"""mix.eval_runs 가 앱(Claude 데스크톱 + MCP) 답을 받게 한다. 한 번만 돌리면 된다(다시 돌려도 같다).

- query_mode 에 'app' 허용 (ko, en, app)
- similarity 를 비워 둘 수 있게 (앱은 고른 순서만 보여 준다)
- measured 칸(앱 답이 측정용인가). 이미 들어 있던 앱 답은 측정용 아님(false)으로 표시한다
지우는 줄은 없다. 바꾸는 것은 이미 있던 앱 답의 measured 표시뿐. 앞뒤로 줄 수·내용 요약을 비교해 다르면 되돌린다.

사용: .venv\\Scripts\\python migrate_app_mode.py [--db podcast]
"""

import argparse
import sys

import mixdb

DIGEST = """select count(*), md5(coalesce(string_agg(format('%s/%s/%s/%s/%s', run_id, rank, query_mode, episode_id,
                                                          similarity), ',' order by id), ''))
            from mix.eval_runs"""


def migrate(conn):
    """바꿨으면 True, 이미 되어 있으면 False."""
    mixdb.ensure_schema(conn)
    if mixdb.has_app_mode(conn):
        return False
    with conn.transaction():
        before = conn.execute(DIGEST).fetchone()
        conn.execute("""
            alter table mix.eval_runs drop constraint if exists eval_runs_query_mode_check;
            alter table mix.eval_runs add constraint eval_runs_query_mode_check
                check (query_mode in ('ko', 'en', 'app'));
            alter table mix.eval_runs alter column similarity drop not null;
            alter table mix.eval_runs add column if not exists measured boolean;
            update mix.eval_runs set measured = false where query_mode = 'app' and measured is null;
        """)
        if conn.execute(DIGEST).fetchone() != before or not mixdb.has_app_mode(conn):
            raise RuntimeError("eval_runs 가 달라짐 — 되돌림")
    return True


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="podcast")
    args = ap.parse_args(argv)
    with mixdb.connect(args.db) as conn:
        print("바꿈: query_mode 에 app, similarity 빈칸 허용, measured 칸 (있던 앱 답은 측정용 아님)" if migrate(conn) else "이미 되어 있음")
    return 0


if __name__ == "__main__":
    sys.exit(main())
