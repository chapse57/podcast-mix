"""검색 실행과 판정을 보여 준다.

1) 비교 표: 실제로 실행한 (모델, 방식 ko/en, 거르기) 조합마다 칸 하나. 질문마다 가장 최근 실행의
   상위 5개 점수, 판정, 0점 수, 2점 수
2) 실행별 목록: 상위 5개 점수, 판정, 미판정 수
합격 = 0점 없음 그리고 2점 하나 이상. 미판정이 남았고 0점이 없으면 '미정'.

사용: .venv\Scripts\python report.py
"""

import sys

import mixdb
from evaluation import CIRCLED, PASS, compare_table, report_rows


def fmt_scores(scores):
    return " ".join("?" if x is None else str(x) for x in scores)


def short(model):
    return model.split("/")[-1]


def col_name(col):
    model, mode, filtered = col
    return f"{short(model)} {mode}" + (" 거름" if filtered else "")


def main():
    with mixdb.connect() as conn:
        rows = report_rows(conn)
    if not rows:
        print("검색 기록이 없습니다. search.py 부터")
        return 0

    table = compare_table(rows)
    cols = sorted(table, key=lambda c: (c[0], c[2], c[1] != "ko"))  # 모델 → 거르기 → ko 먼저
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
        print(f"| {r['ran_at'].astimezone():%m-%d %H:%M} | {short(r['model'])} | {no} | {r['mode']} "
              f"| {'거름' if r['filtered'] else ''} | {r['question']} | {fmt_scores(r['scores'])} "
              f"| {r['verdict']} | {r['unjudged']} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
