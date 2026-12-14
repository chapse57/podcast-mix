"""검색 실행과 판정을 보여 준다.

기본: 요약 표 하나. 실제로 실행한 (모델, 방식 ko/en, 거르기 판) 조합마다 칸 하나, 질문마다 가장 최근 실행의
     상위 5개 점수·판정·0점 수·2점 수. 옛 판 거르기(v1) 칸은 숨긴다.
     Claude 앱(MCP) 답을 app_answers.py --measured 로 넣었으면 같은 모델(e5) 칸들 바로 옆에 '앱' 칸
     (앱이 보여 준 순서, 못 찾은 답은 빠짐, 측정용 아닌 앱 답은 안 씀).
     RAG 서비스 답을 service_answers.py 로 넣었으면 앱 칸 옆에 '서비스' 칸(서비스가 고른 순서), 그리고
     서비스 칸 최근 실행의 근거 검사: 결과 밖 n개, 지어낸 소개 n개 (grounding.py).
칸마다 '채널최대 N' = 상위 5개 중 한 채널이 차지한 최대 개수.
쇼 정보 비교(e5_show 실행이 있으면): e5 en 거름v2 / e5_show en 거름v2 / e5_show en 거름v2(short 끔) 세 칸과,
short 끔 칸에서 거름v2 였으면 빠졌을 에피소드(점수 뒤 ^) 표.
--all: 옛 판 칸까지, 그리고 실행별 목록, e5 거르기로 상위 5에서 빠진 에피소드 표.
점수는 진우 판정이 먼저고, 진우 판정이 없는 자리는 claude 판정으로 채우고 * 를 붙인다.
--judge claude 면 claude 판정을 먼저 쓴다(모델끼리 같은 판정자로 비교할 때).
합격 = 0점 없음 그리고 2점 하나 이상. 미판정이 남았고 0점이 없으면 '미정'.

사용: .venv\\Scripts\\python report.py [--all] [--judge claude]
"""

import argparse
import sys

import grounding
import mixdb
import textfilter
from embedding import MODELS
from evaluation import (APP, CIRCLED, CLAUDE, JINWOO, PASS, SERVICE, column_mode, compare_table, dropped_by_filter,
                        report_rows)


def cell(text):
    """표 칸 안의 | 가 칸을 나누지 않게."""
    return str(text).replace("|", "\\|")


def fmt_scores(scores, judges=None, marks=None):
    """점수 목록. claude 판정은 *, marks(같은 길이의 참/거짓)가 참인 자리는 ^."""
    judges = judges or [None] * len(scores)
    marks = marks or [False] * len(scores)
    return " ".join(("?" if s is None else f"{s}*" if j == CLAUDE else str(s)) + ("^" if m else "")
                    for s, j, m in zip(scores, judges, marks))


def short(model):
    return model.split("/")[-1]


MODE_ORDER = {"ko": 0, "en": 1, APP: 2, SERVICE: 3}


def col_name(col):
    """앱 칸은 '앱 (e5 거름v2)': 앱이 쓴 검색 도구가 e5 + 거르기 v2 다. 서비스 칸도 같은 모양."""
    model, mode, filter_version = col
    fv = f" 거름v{filter_version}" if filter_version else ""
    if mode == APP:
        return f"앱 ({short(model)}{fv})"
    if mode == SERVICE:
        return f"서비스 ({short(model)}{fv})"
    return f"{short(model)} {mode}{fv}"


def fmt_cell(x, marks=None):
    return (f"{fmt_scores(x['scores'], x['judges'], marks)} · {x['verdict']} · 0점 {x['zeros']} · 2점 {x['twos']}"
            f" · 채널최대 {x.get('channel_max', '?')}")


def print_summary(table, show_old=False):
    cols = [c for c in table if show_old or c[2] is None or c[2] >= textfilter.VERSION]
    # 모델 → (앱·서비스는 그 모델 칸 끝) → 거르기 판 → ko·en·앱·서비스
    cols.sort(key=lambda c: (c[0], c[1] in (APP, SERVICE), c[2] or 0, MODE_ORDER.get(c[1], 9)))
    nos = sorted({no for c in cols for no in table[c]})
    print("## 요약 (모델·방식·거르기 조합마다, 질문마다 최근 실행. * = claude 판정)")
    print("| 질문 | " + " | ".join(col_name(c) for c in cols) + " |")
    print("|---|" + "---|" * len(cols))
    for no in nos:
        cells = []
        for c in cols:
            x = table[c].get(no)
            cells.append("—" if x is None else fmt_cell(x))
        print(f"| {CIRCLED[no - 1]} | " + " | ".join(cells) + " |")
    totals = []
    for c in cols:
        xs = table[c].values()
        totals.append(f"합격 {sum(x['verdict'] == PASS for x in xs)}/{len(xs)} · 0점 {sum(x['zeros'] for x in xs)} "
                      f"· 2점 {sum(x['twos'] for x in xs)} · 미판정 {sum(x['unjudged'] for x in xs)} "
                      f"· claude {sum(x['by_claude'] for x in xs)}")
    print("| 합계 | " + " | ".join(totals) + " |")


SHOW_COMPARE = [("지금: e5 en 거름v2", "e5-small", "en"),
                ("새1: e5_show en 거름v2", "e5_show", "en"),
                ("새2: e5_show en 거름v2(short 끔)", "e5_show", column_mode("en", "short"))]


def print_show_compare(conn, table):
    """쇼 정보(e5_show) 전후 비교 세 칸. 새2 에서 거름v2 였으면 빠졌을 에피소드는 ^ 와 따로 표."""
    cols = [(label, (MODELS[key].name, mode, textfilter.VERSION)) for label, key, mode in SHOW_COMPARE]
    if not any(c in table for _, c in cols[1:]):
        return
    full = textfilter.excluded_episodes(conn)          # 거름v2 전부 켰을 때 빠지는 것
    print()
    print("## 쇼 정보 비교 (영어 문장, 상위 5, 질문마다 최근 실행. ^ = 거름v2 였으면 빠졌을 에피소드)")
    print("| 질문 | " + " | ".join(label for label, _ in cols) + " |")
    print("|---|" + "---|" * len(cols))
    nos = sorted({no for _, c in cols for no in table.get(c, {})})
    would_drop = []
    for no in nos:
        cells = []
        for label, c in cols:
            x = table.get(c, {}).get(no)
            if x is None:
                cells.append("—")
                continue
            marks = [bool(x.get("filter_skip")) and eid in full for eid in x["episode_ids"]]
            cells.append(fmt_cell(x, marks))
            would_drop += [(no, label, rank, eid, full[eid]) for rank, (eid, m)
                           in enumerate(zip(x["episode_ids"], marks), 1) if m]
        print(f"| {CIRCLED[no - 1]} | " + " | ".join(cells) + " |")
    print()
    print("### 새2 에서 거름v2 였으면 빠졌을 에피소드")
    if not would_drop:
        print("없음")
        return
    print("| 질문 | 순위 | 채널 | 제목 | 거르기 이유 |")
    print("|---|---|---|---|---|")
    for no, _label, rank, eid, reason in would_drop:
        show, title = conn.execute(
            """select coalesce(s.title, '(채널 없음)'), e.title from public.episodes e
               left join public.shows s on s.trackid = e.show_trackid where e.episode_id = %s""", (eid,)).fetchone()
        reason = {"short": "내용 짧음", "not_en": "영어 아님"}.get(reason, reason)
        print(f"| {CIRCLED[no - 1]} | {rank} | {cell(show)} | {cell(title)} | {reason} |")


def print_grounding(conn, table):
    """서비스 칸(질문마다 최근 실행)의 근거 검사: 결과 밖, 근거 문장, 지어낸 소개. 서비스 칸이 없으면 안 보인다."""
    cols = sorted(c for c in table if c[1] == SERVICE)
    if not cols:
        return
    print()
    print("## 서비스 근거 검사 (서비스 칸의 질문마다 최근 실행, grounding.py)")
    print("| 칸 | 질문 | 고른 수 | 결과 밖 | 근거 문장이 쇼노트에 없음 | 지어낸 소개 | 소개 판정 안 함 |")
    print("|---|---|---|---|---|---|---|")
    run_ids = []
    for c in cols:
        for no in sorted(table[c]):
            run_id = table[c][no]["run_id"]
            run_ids.append(run_id)
            s = grounding.summarize(conn, [run_id])
            made_up = s["made_up"] if s["table"] else "?"
            note = " (service_runs 기록 없음)" if s["no_record"] else ""
            print(f"| {col_name(c)} | {CIRCLED[no - 1]}{note} | {s['picks']} | {s['outside']} | {s['evidence_bad']} "
                  f"| {made_up} | {s['unjudged'] if s['table'] else '?'} |")
    print()
    print("합계: " + grounding.summary_line(grounding.summarize(conn, run_ids)))


def print_runs(rows):
    print()
    print("## 실행별")
    print("| 시각 | 모델 | 질문 | 방식 | 거르기 | 문장 | 상위 5개 점수 | 판정 | 미판정 |")
    print("|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        no = CIRCLED[r["question_no"] - 1] if r["question_no"] else "자유"
        fv = f"v{r['filter_version']}" if r["filter_version"] else ("거름" if r["filtered"] else "")
        mode = column_mode(r["mode"], r.get("filter_skip")) + (
            " (측정 아님)" if r["mode"] == APP and not r.get("measured") else "")
        print(f"| {r['ran_at'].astimezone():%m-%d %H:%M} | {short(r['model'])} | {no} | {mode} "
              f"| {fv} | {cell(r['question'])} | {fmt_scores(r['scores'], r['judges'])} "
              f"| {r['verdict']} | {r['unjudged']} |")


def print_dropped(conn, model):
    """거르기 없는 상위 5에는 있었는데 지금 판 거르기 상위 5에서는 빠진 에피소드."""
    rows = dropped_by_filter(conn, model)
    print()
    print(f"## {short(model)}: 거르기 v{textfilter.VERSION} 로 상위 5에서 빠진 에피소드 (거르기 없는 최근 실행과 비교)")
    if not rows:
        print("없음 (비교할 실행이 없거나 빠진 것이 없음)")
        return
    print("| 질문 | 방식 | 원래 순위 | 채널 | 제목 | 점수 | 거르기 이유 |")
    print("|---|---|---|---|---|---|---|")
    for r in rows:
        score = "?" if r["score"] is None else r["score"]
        reason = {"short": "내용 짧음", "not_en": "영어 아님", None: "-"}[r["reason"]]
        print(f"| {CIRCLED[r['question_no'] - 1]} | {r['mode']} | {r['rank']} | {cell(r['show'])} "
              f"| {cell(r['title'])} | {score} | {reason} |")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="옛 판 칸, 실행별 목록, 거르기로 빠진 표까지")
    ap.add_argument("--judge", choices=[JINWOO, CLAUDE], default=JINWOO,
                    help="먼저 쓸 판정자 (claude: 모델끼리 같은 판정자로 비교할 때)")
    args = ap.parse_args(argv)
    with mixdb.connect() as conn:
        rows = report_rows(conn, first=args.judge)
        if not rows:
            print("검색 기록이 없습니다. search.py 부터")
            return 0
        table = compare_table(rows)
        print_summary(table, show_old=args.all)
        print_show_compare(conn, table)
        print_grounding(conn, table)
        if args.all:
            print_runs(rows)
            print_dropped(conn, MODELS["e5-small"].name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
