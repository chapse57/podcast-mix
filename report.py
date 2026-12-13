"""실행별로 질문마다 상위 5개 점수, 합격 여부, 미판정 수를 보여 준다.
합격 = 0점 없음 그리고 2점 하나 이상. 미판정이 남았고 0점이 없으면 '미정'.

사용: .venv\\Scripts\\python report.py
"""

import sys

import mixdb
from evaluation import PASS, report_rows


def main():
    with mixdb.connect() as conn:
        rows = report_rows(conn)
    if not rows:
        print("검색 기록이 없습니다. search.py 부터")
        return 0
    print("| 시각 | 모델 | 방식 | 질문 | 상위 5개 점수 | 판정 | 미판정 |")
    print("|---|---|---|---|---|---|---|")
    for r in rows:
        scores = " ".join("?" if x is None else str(x) for x in r["scores"])
        print(f"| {r['ran_at'].astimezone():%m-%d %H:%M} | {r['model'].split('/')[-1]} | {r['mode']} | {r['question']} "
              f"| {scores} | {r['verdict']} | {r['unjudged']} |")
    print()
    for model in sorted({r["model"] for r in rows}):
        mine = [r for r in rows if r["model"] == model]
        print(f"{model}: 실행 {len(mine)}개 중 합격 {sum(r['verdict'] == PASS for r in mine)}, "
              f"미판정 {sum(r['unjudged'] for r in mine)}개")
    return 0


if __name__ == "__main__":
    sys.exit(main())
