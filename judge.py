"""검색 결과 중 아직 판정 안 된 (질문 번호, 에피소드)를 RUBRIC.md 기준과 함께 하나씩 보여 주고 0/1/2 를 받는다.
한국어로 찾든 영어로 찾든 같은 번호·에피소드면 판정을 한 번만 한다.
한 개 입력할 때마다 저장되므로 중간에 그만둬도(q, Ctrl+C) 남는다. 이미 판정한 건 다시 묻지 않는다.
옛 판 거르기 검색(eval_runs.filter_version 이 지금 판보다 낮은 것)은 채점 대상에서 뺀다. 기록은 남는다.

사용:
  .venv\\Scripts\\python judge.py                       판정 안 된 것 매기기
  .venv\\Scripts\\python judge.py --latest-filtered e5  e5 최근 거르기 검색(질문×ko/en 마다 하나)에 나온 것만
  .venv\\Scripts\\python judge.py --app                 Claude 앱 답(app_answers.py 로 넣은 측정용) 중 미판정만
  .venv\\Scripts\\python judge.py --ask                 claude 가 먼저 매기고 0점·2점이 갈릴 만하다고 넘긴 앱 답만,
                                                        쇼노트 전문·claude 점수·이유와 함께 진우가 매기기
  .venv\\Scripts\\python judge.py --list                질문 번호 보기 (RUBRIC.md 의 ①②③)
  .venv\\Scripts\\python judge.py --redo 2              2번 질문의 판정을 다시 매기기 (Enter = 그대로)
  .venv\\Scripts\\python judge.py --disagree            0점 여부가 claude 와 갈린 것만, 쇼노트 전문·claude 이유와
                                                        함께 다시 매기기 (Enter = 진우 점수 그대로)
질문을 번호로 고르는 건 Windows 에서 한글 인자가 깨지는 문제를 피하려고.
"""

import argparse
import sys

import mixdb
from embedding import get_spec
from evaluation import APP, ask_loop, disagree_loop, judge_loop, load_rubric, redo_loop


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--redo", type=int, metavar="질문번호")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--latest-filtered", metavar="모델", help="e5 | qwen: 그 모델의 최근 거르기 검색 결과만 채점")
    ap.add_argument("--app", action="store_true", help="Claude 앱 답(방식 app) 중 미판정만 채점")
    ap.add_argument("--ask", action="store_true", help="claude 가 진우 확인으로 넘긴 앱 답만 매기기")
    ap.add_argument("--disagree", action="store_true", help="0점 여부가 claude 와 갈린 것만 다시 매기기")
    args = ap.parse_args(argv)
    rubric = load_rubric()
    if args.list:
        for q in rubric.questions:
            print(f"{q.no}. {q.ko}" + (f"\n   en: {q.en}" if q.en else ""))
        return 0
    with mixdb.connect() as conn:
        mixdb.ensure_schema(conn)  # judgment_history, filter_version 이 없으면 만든다
        if args.ask:
            ask_loop(conn, rubric=rubric)
        elif args.disagree:
            disagree_loop(conn, rubric=rubric)
        elif args.redo is not None:
            redo_loop(conn, args.redo, rubric=rubric)
        else:
            model = get_spec(args.latest_filtered).hf_name if args.latest_filtered else None
            judge_loop(conn, rubric=rubric, latest_model=model, mode=APP if args.app else None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
