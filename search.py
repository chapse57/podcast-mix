"""질문으로 에피소드를 찾고 mix.eval_runs 에 남긴다.

사용:
  .venv\\Scripts\\python search.py 2 --lang en --model e5     RUBRIC.md 2번 질문의 영어 문장으로
  .venv\\Scripts\\python search.py 1 --model qwen             1번 질문의 한국어 문장으로 (--lang 기본 ko)
  .venv\\Scripts\\python search.py "아무 문장" --model e5      자유 질문 (번호가 없으면 판정하지 않음)
번호로 고르는 건 Windows 에서 한글 인자가 깨지는 문제를 피하려고. 문장은 RUBRIC.md 에서 읽는다.
"""

import argparse
import sys

import mixdb
from embedding import encode_queries, get_spec, load_model
from evaluation import load_rubric, search_with_vector


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("question", help="RUBRIC.md 질문 번호 또는 문장")
    ap.add_argument("--model", required=True, help="e5 | qwen")
    ap.add_argument("--lang", choices=["ko", "en"], default="ko", help="질문 방식")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--db", default="podcast")
    args = ap.parse_args(argv)
    rubric = load_rubric()
    if args.question.isdigit():
        no = int(args.question)
        text = rubric.get(no).text(args.lang)
    else:
        text = args.question
        no = rubric.number_of(text)  # RUBRIC.md 문장과 똑같으면 그 번호로 친다

    spec = get_spec(args.model)
    model = load_model(spec)
    qvec = encode_queries(model, spec, [text])[0]
    with mixdb.connect(args.db) as conn:
        missing = mixdb.count_missing(conn, spec)
        if missing:
            print(f"주의: {spec.key} 벡터가 없는 에피소드 {missing}개는 검색에서 빠집니다")
        run_id, rows = search_with_vector(conn, spec, qvec, text, args.top, args.lang, no)
    head = f"{no}번" if no else "자유 질문(판정 안 함)"
    print(f"{head} [{args.lang}] {text}  (모델 {spec.key}, run {run_id})")
    for rank, _eid, show, title, sim in rows:
        print(f"{rank:>2}. [{sim:.3f}] {show} — {title}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
