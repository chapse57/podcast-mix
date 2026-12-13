"""검색 결과 중 아직 판정 안 된 (질문 번호, 에피소드)를 RUBRIC.md 기준과 함께 하나씩 보여 주고 0/1/2 를 받는다.
한국어로 찾든 영어로 찾든 같은 번호·에피소드면 판정을 한 번만 한다.
한 개 입력할 때마다 저장되므로 중간에 그만둬도(q, Ctrl+C) 남는다. 이미 판정한 건 다시 묻지 않는다.

사용:
  .venv\\Scripts\\python judge.py              판정 안 된 것 매기기
  .venv\\Scripts\\python judge.py --list       질문 번호 보기 (RUBRIC.md 의 ①②③)
  .venv\\Scripts\\python judge.py --redo 2     2번 질문의 판정을 다시 매기기 (Enter = 그대로)
질문을 번호로 고르는 건 Windows 에서 한글 인자가 깨지는 문제를 피하려고.
"""

import argparse
import sys

import mixdb
from evaluation import judge_loop, load_rubric, redo_loop


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--redo", type=int, metavar="질문번호")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args(argv)
    rubric = load_rubric()
    if args.list:
        for q in rubric.questions:
            print(f"{q.no}. {q.ko}" + (f"\n   en: {q.en}" if q.en else ""))
        return 0
    with mixdb.connect() as conn:
        mixdb.ensure_schema(conn)  # judgment_history 가 없으면 만든다
        if args.redo is not None:
            redo_loop(conn, args.redo, rubric=rubric)
        else:
            judge_loop(conn, rubric=rubric)
    return 0


if __name__ == "__main__":
    sys.exit(main())
