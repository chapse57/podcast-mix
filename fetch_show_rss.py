"""shows.rssurl 에서 팟캐스트 소개글(쇼 설명)을 받아 JSON 파일로 저장한다. DB 에는 쓰지 않는다(읽기만).

- 소개글: <channel> 의 itunes:summary, description, itunes:subtitle 중 가장 긴 것. HTML 태그·엔티티는 글로 바꾼다
- 대본 링크: 에피소드(<item>)에 podcast:transcript 가 하나라도 있으면 has_transcript (세기만 한다)
- 받지 못한 채널도 빼지 않고 ok=false, error 에 이유를 적는다
- RSS 원문은 저장하지 않는다(밖에서 받은 파일이라 필요한 글만 뽑아 둔다)

DB 에 넣는 것은 load_show_info.py (진우가 실행).

사용: .venv\\Scripts\\python fetch_show_rss.py [--out data\\show_info.json] [--db podcast]
"""

import argparse
import html
import json
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import mixdb

ROOT = Path(__file__).resolve().parent
DEFAULT_OUT = ROOT / "data" / "show_info.json"
USER_AGENT = "podcast-mix-dev/0.1 (RSS reader)"
TIMEOUT = 30
MAX_BYTES = 80 * 1024 * 1024   # 이보다 큰 피드는 받다 멈춘다
WORKERS = 6

ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
PODCAST_NS = "{https://podcastindex.org/namespace/1.0}"


def html_to_text(text):
    """HTML 쇼 설명 → 글. <br>, </p> 는 줄바꿈 대신 공백, 태그는 지우고 엔티티는 풀고 공백을 하나로."""
    text = re.sub(r"(?i)<\s*(br|/p|/li|/div)\s*/?>", " ", text or "")
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(html.unescape(text).split())


def parse_feed(data):
    """RSS 바이트 → (소개글, has_transcript, transcript 가 있는 에피소드 수). 깨진 XML 이면 ValueError."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise ValueError(f"XML 아님: {e}") from None
    channel = root.find("channel")
    if channel is None:
        raise ValueError("RSS <channel> 없음")
    cands = [channel.findtext(tag) for tag in (f"{ITUNES}summary", "description", f"{ITUNES}subtitle")]
    texts = [html_to_text(t) for t in cands if t]
    desc = max(texts, key=len) if texts else ""
    n_tr = sum(1 for item in channel.iter("item") if item.find(f"{PODCAST_NS}transcript") is not None)
    return desc, n_tr > 0, n_tr


def fetch(url, timeout=TIMEOUT):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/rss+xml, */*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(f"피드가 {MAX_BYTES // 1024 // 1024}MB 보다 큼")
    return data


def fetch_show(show, getter=fetch):
    """show: (trackid, 채널 이름, rssurl) → 결과 dict. 실패해도 예외 대신 ok=false."""
    trackid, title, url = show
    out = {"trackid": trackid, "title": title, "rssurl": url, "ok": False, "description": "",
           "has_transcript": False, "transcript_items": 0, "error": None,
           "fetched_at": datetime.now().astimezone().isoformat(timespec="seconds")}
    if not (url or "").strip():
        out["error"] = "rssurl 비어 있음"
        return out
    try:
        desc, has_tr, n_tr = parse_feed(getter(url))
    except Exception as e:  # noqa: BLE001  채널 하나 실패로 전체를 멈추지 않는다
        out["error"] = f"{type(e).__name__}: {e}"[:300]
        return out
    out.update(description=desc, has_transcript=has_tr, transcript_items=n_tr)
    if desc:
        out["ok"] = True
    else:
        out["error"] = "피드에 소개글이 비어 있음"
    return out


def load_shows(conn):
    return conn.execute("select trackid, title, rssurl from public.shows order by trackid").fetchall()


def fetch_all(shows, getter=fetch, workers=WORKERS):
    with ThreadPoolExecutor(workers) as ex:
        return list(ex.map(lambda s: fetch_show(s, getter), shows))


def summarize(results):
    fails = [r for r in results if not r["ok"]]
    lines = [f"채널 {len(results)}개: 소개글 받음 {len(results) - len(fails)}, 실패 {len(fails)}",
             f"대본 링크(podcast:transcript)가 있는 채널: {sum(r['has_transcript'] for r in results)}개"]
    for r in fails:
        lines.append(f"  실패: {r['title']} ({r['trackid']}) — {r['error']}")
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--db", default="podcast")
    args = ap.parse_args(argv)
    with mixdb.connect(args.db) as conn:
        shows = load_shows(conn)
    t0 = time.perf_counter()
    results = fetch_all(shows)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    for line in summarize(results):
        print(line)
    print(f"→ {out} ({time.perf_counter() - t0:.0f}초)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
