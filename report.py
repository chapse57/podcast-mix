"""검색 실행과 판정을 보여 준다.

기본: 요약 표 하나. 실제로 실행한 (모델, 방식 ko/en, 거르기 판) 조합마다 칸 하나, 질문마다 가장 최근 실행의
     상위 5개 점수·판정·0점 수·2점 수. 옛 판 거르기(v1) 칸은 숨긴다.
     Claude 앱(MCP) 답을 app_answers.py --measured 로 넣었으면 같은 모델(e5) 칸들 바로 옆에 '앱' 칸
     (앱이 보여 준 순서, 못 찾은 답은 빠짐, 측정용 아닌 앱 답은 안 씀).
--all: 옛 판 칸까지, 그리고 실행별 목록, e5 거르기로 상위 5에서 빠진 에피소드 표.
점수는 진우 판정이 먼저고, 진우 판정이 없는 자리는 claude 판정으로 채우고 * 를 붙인다.
--judge claude 면 claude 판정을 먼저 쓴다(모델끼리 같은 판정자로 비교할 때).
합격 = 0점 없음 그리고 2점 하나 이상. 미판정이 남았고 0점이 없으면 '미정'.

사용: .venv\\Scripts\\python report.py [--all] [--judge claude]
"""

import argparse
import sys

import mixdb
import textfilter
from embedding import MODELS
from evaluation import APP, CIRCLED, CLAUDE, JINWOO, PASS, compare_table, dropped_by_filter, report_rows


def cell(text):
    """표 칸 안의 | 가 칸을 나누지 않게."""
    return str(text).replace("|", "\\|")


def fmt_scores(scores, judges=None):
    judges = judges or [None] * len(scores)
    return " ".join("?" if s is None else f"{s}*" if j == CLAUDE else str(s) for s, j in zip(scores, judges))


def short(model):
    return model.split("/")[-1]


MODE_ORDER = {"ko": 0, "en": 1, APP: 2}


def col_name(col):
    """앱 칸은 '앱 (e5 거름v2)': 앱이 쓴 검색 도구가 e5 + 거르기 v2 다."""
    model, mode, filter_version = col
    fv = f" 거름v{filter_version}" if filter_version else ""
    if mode == APP:
        return f"앱 ({short(model)}{fv})"
    return f"{short(model)} {mode}{fv}"


def print_summary(table, show_old=False):
    cols = [c for c in table if show_old or c[2] is None or c[2] >= textfilter.VERSION]
    cols.sort(key=lambda c: (c[0], c[1] == APP, c[2] or 0, MODE_ORDER.get(c[1], 9)))  # 모델 → (앱은 그 모델 칸 끝) → 거르기 판 → ko·en
    nos = sorted({no for c in cols for no in table[c]})
    print("## 요약 (모델·방식·거르기 조합마다, 질문마다 최근 실행. * = claude 판정)")
    print("| 질문 | " + " | ".join(col_name(c) for c in cols) + " |")
    print("|---|" + "---|" * len(cols))
    for no in nos:
        cells = []
        for c in cols:
            x = table[c].get(no)
            cells.append("—" if x is None else
                         f"{fmt_scores(x['scores'], x['judges'])} · {x['verdict']} · 0점 {x['zeros']} · 2점 {x['twos']}")
        print(f"| {CIRCLED[no - 1]} | " + " | ".join(cells) + " |")
    totals = []
    for c in cols:
        xs = table[c].values()
        totals.append(f"합격 {sum(x['verdict'] == PASS for x in xs)}/{len(xs)} · 0점 {sum(x['zeros'] for x in xs)} "
                      f"· 2점 {sum(x['twos'] for x in xs)} · 미판정 {sum(x['unjudged'] for x in xs)} "
                      f"· claude {sum(x['by_claude'] for x in xs)}")
    print("| 합계 | " + " | ".join(totals) + " |")


def print_runs(rows):
    print()
    print("## 실행별")
    print("| 시각 | 모델 | 질문 | 방식 | 거르기 | 문장 | 상위 5개 점수 | 판정 | 미판정 |")
    print("|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        no = CIRCLED[r["question_no"] - 1] if r["question_no"] else "자유"
        fv = f"v{r['filter_version']}" if r["filter_version"] else ("거름" if r["filtered"] else "")
        mode = r["mode"] + (" (측정 아님)" if r["mode"] == APP and not r.get("measured") else "")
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
        print_summary(compare_table(rows), show_old=args.all)
        if args.all:
            print_runs(rows)
            print_dropped(conn, MODELS["e5-small"].hf_name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
