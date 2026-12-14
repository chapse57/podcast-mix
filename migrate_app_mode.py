"""mix.eval_runs 가 앱(Claude 데스크톱 + MCP) 답을 받게 한다. 한 번만 돌리면 된다(다시 돌려도 같다).

- query_mode 에 'app' 허용 (ko, en, app)
- similarity 를 비워 둘 수 있게 (앱은 고른 순서만 보여 준다)
지우거나 바꾸는 줄은 없다. 앞뒤로 줄 수·내용 요약을 비교해 다르면 되돌린다.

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
        """)
        if conn.execute(DIGEST).fetchone() != before or not mixdb.has_app_mode(conn):
            raise RuntimeError("eval_runs 가 달라짐 — 되돌림")
    return True


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="podcast")
    args = ap.parse_args(argv)
    with mixdb.connect(args.db) as conn:
        print("바꿈: query_mode 에 app, similarity 빈칸 허용" if migrate(conn) else "이미 되어 있음")
    return 0


if __name__ == "__main__":
    sys.exit(main())
