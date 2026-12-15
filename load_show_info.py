"""fetch_show_rss.py 가 만든 JSON 을 mix.show_info 에 넣는다(같은 채널은 새 것으로 덮어씀).
public 은 건드리지 않는다. public.shows 에 없는 trackid 는 넣지 않고 알린다.

사용: .venv\\Scripts\\python load_show_info.py data\\show_info.json [--db podcast]
data/show_info.json 은 git 에 넣지 않는다(채널 소개글은 남이 쓴 글). 형식은 data/show_info.example.json
"""

import argparse
import json
import sys
from pathlib import Path

import mixdb


def load(conn, items):
    """넣은 수, 소개글 받은 수, public.shows 에 없어 뺀 trackid 목록."""
    known = {r[0] for r in conn.execute("select trackid from public.shows")}
    rows = [it for it in items if int(it["trackid"]) in known]
    unknown = [int(it["trackid"]) for it in items if int(it["trackid"]) not in known]
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            """insert into mix.show_info (trackid, rssurl, ok, description, has_transcript, error, fetched_at)
               values (%s, %s, %s, %s, %s, %s, %s)
               on conflict (trackid) do update set rssurl = excluded.rssurl, ok = excluded.ok,
                   description = excluded.description, has_transcript = excluded.has_transcript,
                   error = excluded.error, fetched_at = excluded.fetched_at""",
            [(int(it["trackid"]), it.get("rssurl"), bool(it["ok"]), it.get("description") or "",
              bool(it.get("has_transcript")), it.get("error"), it.get("fetched_at")) for it in rows])
    return len(rows), sum(bool(it["ok"]) for it in rows), unknown


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--db", default="podcast")
    args = ap.parse_args(argv)
    items = json.loads(Path(args.path).read_text(encoding="utf-8"))
    with mixdb.connect(args.db) as conn:
        mixdb.ensure_schema(conn)
        n, ok, unknown = load(conn, items)
        total = conn.execute("select count(*) from public.shows").fetchone()[0]
    print(f"mix.show_info: {n}개 넣음 (소개글 있음 {ok}, 없음 {n - ok}), public.shows {total}개")
    if unknown:
        print(f"public.shows 에 없어 뺀 trackid {len(unknown)}개: {unknown}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
