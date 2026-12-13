"""검색 실행과 판정을 보여 준다.

1) 비교 표: 실제로 실행한 (모델, 방식 ko/en, 거르기) 조합마다 칸 하나. 질문마다 가장 최근 실행의
   상위 5개 점수, 판정, 0점 수, 2점 수
2) 실행별 목록: 상위 5개 점수, 판정, 미판정 수
3) e5 에서 같은 질문·방식일 때 거르기 없는 상위 5에는 있었는데 지금 판 거르기 상위 5에는 없는 에피소드
합격 = 0점 없음 그리고 2점 하나 이상. 미판정이 남았고 0점이 없으면 '미정'.

사용: .venv\\Scripts\\python report.py
"""

import sys

import mixdb
import textfilter
from embedding import MODELS
from evaluation import CIRCLED, PASS, compare_table, dropped_by_filter, report_rows


def fmt_scores(scores):
    return " ".join("?" if x is None else str(x) for x in scores)


def short(model):
    return model.split("/")[-1]


def col_name(col):
    model, mode, filter_version = col
    return f"{short(model)} {mode}" + (f" 거름v{filter_version}" if filter_version else "")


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
        print(f"| {CIRCLED[r['question_no'] - 1]} | {r['mode']} | {r['rank']} | {r['show']} | {r['title']} "
              f"| {score} | {reason} |")


def main():
    with mixdb.connect() as conn:
        rows = report_rows(conn)
        if not rows:
            print("검색 기록이 없습니다. search.py 부터")
            return 0
        report_tables(conn, rows)
    return 0


def report_tables(conn, rows):
    table = compare_table(rows)
    cols = sorted(table, key=lambda c: (c[0], c[2] or 0, c[1] != "ko"))  # 모델 → 거르기 판 → ko 먼저
    nos = sorted({no for c in cols for no in table[c]})
    print("## 비교 (실행한 모델·방식·거르기 조합마다, 질문마다 최근 실행)")
    print("| 질문 | " + " | ".join(col_name(c) for c in cols) + " |")
    print("|---|" + "---|" * len(cols))
    for no in nos:
        cells = []
        for c in cols:
            x = table[c].get(no)
            cells.append("—" if x is None else
                         f"{fmt_scores(x['scores'])} · {x['verdict']} · 0점 {x['zeros']} · 2점 {x['twos']}")
        print(f"| {CIRCLED[no - 1]} | " + " | ".join(cells) + " |")
    totals = []
    for c in cols:
        xs = table[c].values()
        totals.append(f"합격 {sum(x['verdict'] == PASS for x in xs)}/{len(xs)} · 0점 {sum(x['zeros'] for x in xs)} "
                      f"· 2점 {sum(x['twos'] for x in xs)} · 미판정 {sum(x['unjudged'] for x in xs)}")
    print("| 합계 | " + " | ".join(totals) + " |")

    print()
    print("## 실행별")
    print("| 시각 | 모델 | 질문 | 방식 | 거르기 | 문장 | 상위 5개 점수 | 판정 | 미판정 |")
    print("|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        no = CIRCLED[r["question_no"] - 1] if r["question_no"] else "자유"
        fv = f"v{r['filter_version']}" if r["filter_version"] else ("거름" if r["filtered"] else "")
        print(f"| {r['ran_at'].astimezone():%m-%d %H:%M} | {short(r['model'])} | {no} | {r['mode']} "
              f"| {fv} | {r['question']} | {fmt_scores(r['scores'])} "
              f"| {r['verdict']} | {r['unjudged']} |")

    print_dropped(conn, MODELS["e5-small"].hf_name)


if __name__ == "__main__":
    sys.exit(main())
