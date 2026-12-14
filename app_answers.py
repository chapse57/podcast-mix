"""Claude 앱(데스크톱 + MCP) 답을 채점에 넣는다.

1. 앱 답에 나온 제목·채널을 DB 에피소드와 맞춰 episode_id 를 찾는다. 못 찾은 것은 표시만 하고 기록에서 뺀다
2. 고른 에피소드가 그 시각 mcp_server/calls.log 검색 결과 안에 있었는지 본다. 없으면 '결과 밖'(앱이 지어냈거나
   검색 말고 다른 데서 가져온 것)
3. --save 면 mix.eval_runs 에 방식 app 으로 기록한다: 모델 e5, 거르기 v2, 순위 = 앱이 보여 준 순서,
   문장 = 앱에 넣은 한국어 질문(RUBRIC.md). 같은 질문·같은 순서의 앱 실행이 이미 있으면 다시 넣지 않는다.
   --measured 면 측정용으로 넣고, 같은 질문의 이전 앱 답은 측정용 아님으로 표시한다(지우지 않음).
   채점(judge.py --app, report 앱 칸)은 측정용 앱 답의 상위 5개만 쓴다

답 파일(JSON, UTF-8):
  [{"question_no": 1, "time": "2026-12-14T12:21:00+09:00",      time: 앱이 답한 시각(없어도 됨)
    "picks": [{"title": "...", "channel": "..."}, ...]}, ...]     picks: 앱이 보여 준 순서대로
  pick 에 "episode_id" 가 있으면 제목 맞추기 없이 그 에피소드로 한다(DB 에 있는지만 본다). 앞에 붙는 "note" 등
  다른 칸은 읽지 않는다(사람이 보는 메모).
time 이 있으면 그 시각 앞 WINDOW_MIN 분 ~ 뒤 1분의 calls.log 줄만 본다. 없으면 calls.log 전체.

사용:
  .venv\\Scripts\\python app_answers.py 답.json            맞추기·calls.log 확인만 (DB 에 쓰지 않음)
  .venv\\Scripts\\python app_answers.py 답.json --save     그리고 mix.eval_runs 에 기록 (측정용 아님)
  .venv\\Scripts\\python app_answers.py 답.json --save --measured   측정용으로 기록
"""

import argparse
import json
import re
import sys
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path

import mixdb
from embedding import get_spec
from evaluation import APP, load_rubric, pending_judgments, record_app_run
from mcp_server import calllog

MODEL = "e5"
FILTER_VERSION = 2
WINDOW_MIN = 30
MIN_PARTIAL = 12   # 부분 일치(앱이 제목을 줄였을 때)는 이 글자 수 이상일 때만


def norm(text):
    """대소문자·따옴표·문장부호·공백 차이를 없앤다. 'Ep. 12: Love!' → 'ep 12 love'"""
    text = unicodedata.normalize("NFKC", text or "").casefold()
    text = re.sub(r"[‘’´`]", "'", text)
    text = re.sub(r"[^\w']+|_", " ", text).replace("'", "")
    return " ".join(text.split())


def _same(a, b):
    return bool(a) and bool(b) and (a == b or a in b or b in a)


class Catalog:
    """public.episodes 전체의 (episode_id, 정규화 제목, 정규화 채널, 제목, 채널)."""

    def __init__(self, conn):
        self.rows = [(eid, norm(t), norm(s), t, s) for eid, t, s in conn.execute(
            """select e.episode_id, e.title, coalesce(s.title, '') from public.episodes e
               left join public.shows s on s.trackid = e.show_trackid""")]

    def by_id(self, episode_id):
        """(제목, 채널) 또는 None."""
        if not hasattr(self, "_ids"):
            self._ids = {r[0]: (r[3], r[4]) for r in self.rows}
        return self._ids.get(episode_id)

    def match(self, title, channel=None, prefer=()):
        """(episode_id 또는 None, 설명). prefer: calls.log 에 나온 episode_id 들(같은 제목이 여럿일 때 고르는 데 씀)."""
        nt, nc = norm(title), norm(channel)
        if not nt:
            return None, "제목 없음"
        cands = [r for r in self.rows if r[1] == nt]
        how = "제목 일치"
        if not cands and len(nt) >= MIN_PARTIAL:
            cands = [r for r in self.rows if len(r[1]) >= MIN_PARTIAL and _same(nt, r[1])]
            how = "제목 부분 일치"
        if not cands:
            return None, "DB 에 그 제목이 없음"
        if nc:
            by_channel = [r for r in cands if _same(nc, r[2])]
            if by_channel:
                cands, how = by_channel, how + "·채널 일치"
            elif len(cands) == 1:
                how += f"·채널 다름(DB: {cands[0][4]})"
            else:
                return None, f"제목이 같은 것 {len(cands)}개, 채널이 맞는 것 없음"
        if len(cands) > 1:
            logged = [r for r in cands if r[0] in prefer]
            if len(logged) == 1:
                cands, how = logged, how + "·calls.log 로 고름"
            else:
                return None, f"후보 {len(cands)}개: " + ", ".join(str(r[0]) for r in cands[:5])
        return cands[0][0], how


def read_log(path):
    """calls.log 의 성공한 줄들: [(시각, query, {episode_id: 순위})]. 깨진 줄은 건너뛴다."""
    out = []
    p = Path(path)
    if not p.exists():
        return out
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(line)
            out.append((datetime.fromisoformat(e["time"]), e["query"],
                        {r["episode_id"]: r["rank"] for r in e["results"]}))
        except (ValueError, KeyError, TypeError):
            continue
    return out


def log_window(entries, when=None, minutes=WINDOW_MIN):
    if when is None:
        return entries
    return [e for e in entries if when - timedelta(minutes=minutes) <= e[0] <= when + timedelta(minutes=1)]


def seen_in(entries, episode_id):
    """그 에피소드가 나온 calls.log 줄들: [(시각, query, 순위)]."""
    return [(t, q, ranks[episode_id]) for t, q, ranks in entries if episode_id in ranks]


def load_answers(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    answers = []
    for a in data:
        when = datetime.fromisoformat(a["time"]) if a.get("time") else None
        if when is not None and when.tzinfo is None:
            when = when.astimezone()
        answers.append({"question_no": int(a["question_no"]), "time": when,
                        "picks": [(p.get("title"), p.get("channel"), int(p["episode_id"]) if p.get("episode_id")
                                   else None) for p in a["picks"]]})
    return answers


def check_answer(catalog, answer, log_entries):
    """답 하나를 맞추고 calls.log 를 본다. [{rank, title, channel, episode_id, how, seen}]"""
    window = log_window(log_entries, answer["time"])
    prefer = {eid for _, _, ranks in window for eid in ranks}
    out = []
    for rank, (title, channel, *given) in enumerate(answer["picks"], 1):
        given = given[0] if given else None
        if given is not None:
            found = catalog.by_id(given)
            eid, how = (given, "episode_id 직접") if found else (None, "DB 에 그 episode_id 가 없음")
            title, channel = found or (title or "", channel)
        else:
            eid, how = catalog.match(title, channel, prefer)
        out.append({"rank": rank, "title": title, "channel": channel, "episode_id": eid, "how": how,
                    "seen": seen_in(window, eid) if eid else []})
    return out


def already_saved(conn, spec, question_no, episode_ids):
    """같은 질문·같은 순서(순위, episode_id)의 앱 실행이 이미 있는가."""
    want = [list(x) for x in episode_ids]
    for (got,) in conn.execute(
            """select array_agg(array[rank::bigint, episode_id] order by rank) from mix.eval_runs
               where query_mode = %s and model = %s and question_no = %s group by run_id""",
            (APP, spec.hf_name, question_no)):
        if [list(x) for x in got] == want:
            return True
    return False


def run(conn, answers, log_entries, save=False, out=print, rubric=None, measured=False):
    """돌려주는 값: {'unmatched': 못 찾은 수, 'outside': 결과 밖 수, 'saved': 기록한 실행 수, 'pending': ...}"""
    rubric = rubric or load_rubric()
    spec = get_spec(MODEL)
    catalog = Catalog(conn)
    stats = {"unmatched": 0, "outside": 0, "saved": 0, "skipped": 0}
    for a in answers:
        q = rubric.get(a["question_no"])
        checked = check_answer(catalog, a, log_entries)
        when = f"{a['time']:%m-%d %H:%M}" if a["time"] else "시각 없음(calls.log 전체)"
        out("")
        out(f"## {q.label}  ({when})")
        out("| 순위 | 채널 | 제목 | episode_id | 맞춘 방법 | calls.log |")
        out("|---|---|---|---|---|---|")
        for c in checked:
            if c["episode_id"] is None:
                stats["unmatched"] += 1
                log = "-"
            elif c["seen"]:
                log = "; ".join(f"{t:%H:%M:%S} {r}위 \"{qq}\"" for t, qq, r in c["seen"][:3])
            else:
                stats["outside"] += 1
                log = "**결과 밖**"
            channel, title = (str(x or "").replace("|", "\\|") for x in (c["channel"], c["title"]))
            out(f"| {c['rank']} | {channel} | {title} | {c['episode_id'] or '못 찾음'} "
                f"| {c['how']} | {log} |")
        picks = [(c["rank"], c["episode_id"]) for c in checked if c["episode_id"] is not None]
        if not save:
            continue
        if not picks:
            out("기록 안 함: 찾은 에피소드가 없음")
        elif already_saved(conn, spec, q.no, picks):
            stats["skipped"] += 1
            out("기록 안 함: 같은 앱 답이 이미 있음")
        else:
            record_app_run(conn, spec, q.no, q.ko, picks, FILTER_VERSION, a["time"], measured=measured)
            stats["saved"] += 1
            out(f"기록함: {len(picks)}개 (방식 app, {spec.key}, 거르기 v{FILTER_VERSION}, "
                + ("측정용, 이 질문의 이전 앱 답은 측정용 아님으로 표시)" if measured else "측정용 아님)"))
    out("")
    out(f"못 찾음 {stats['unmatched']}개, calls.log 결과 밖 {stats['outside']}개, "
        f"기록 {stats['saved']}개 실행" + (f", 이미 있어 건너뜀 {stats['skipped']}개" if stats["skipped"] else ""))
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("answers", help="앱 답 JSON 파일")
    ap.add_argument("--save", action="store_true", help="mix.eval_runs 에 방식 app 으로 기록")
    ap.add_argument("--measured", action="store_true",
                    help="측정용으로 기록 (같은 질문의 이전 앱 답은 측정용 아님으로 표시)")
    ap.add_argument("--log", default=str(calllog.default_path()), help="calls.log 위치")
    ap.add_argument("--db", default="podcast")
    args = ap.parse_args(argv)
    with mixdb.connect(args.db) as conn:
        if args.measured and not args.save:
            ap.error("--measured 는 --save 와 함께")
        run(conn, load_answers(args.answers), read_log(args.log), save=args.save, measured=args.measured)
        if args.save:
            n = len(pending_judgments(conn, mode=APP))
            print(f"측정용 앱 답(상위 5) 중 미판정 {n}개")
    return 0


if __name__ == "__main__":
    sys.exit(main())
