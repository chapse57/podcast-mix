"""eval_runs.filter_version 이 생기기 전에 돌린 거르기 검색에 판 번호를 붙인다. 한 번만 돌리면 된다.

2026-12-13 거르기 검색은 두 번 돌았다: v1 20:57~21:01(KST), v2 21:16~21:20. 그 사이 21:10 을 경계로 나눈다.
지우는 것은 없다. 판 번호가 없는 거르기 실행에만 붙인다.

사용: .venv\\Scripts\\python migrate_filter_version.py [--db podcast]
"""

import argparse
import sys

import mixdb

CUTOFF = "2026-12-13 21:10:00+09"


def backfill(conn, cutoff=CUTOFF):
    """판 번호를 붙이고 {판: 실행 수}를 돌려준다."""
    mixdb.ensure_schema(conn)
    with conn.transaction():
        conn.execute("""update mix.eval_runs r set filter_version = case when x.started < %s then 1 else 2 end
                        from (select run_id, min(ran_at) as started from mix.eval_runs group by run_id) x
                        where r.run_id = x.run_id and r.filtered and r.filter_version is null""", (cutoff,))
        left = conn.execute("select count(*) from mix.eval_runs where filtered and filter_version is null").fetchone()[0]
        if left:
            raise RuntimeError(f"판 번호가 안 붙은 거르기 줄 {left}개")
    return dict(conn.execute("select filter_version, count(distinct run_id) from mix.eval_runs "
                             "where filtered group by 1 order by 1").fetchall())


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="podcast")
    args = ap.parse_args(argv)
    with mixdb.connect(args.db) as conn:
        print("거르기 실행 수(판별):", backfill(conn))
    return 0


if __name__ == "__main__":
    sys.exit(main())
