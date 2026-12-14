"""질문으로 에피소드를 찾고 mix.eval_runs 에 남긴다.

사용:
  .venv\\Scripts\\python search.py 2 --lang en --model e5     RUBRIC.md 2번 질문의 영어 문장으로
  .venv\\Scripts\\python search.py 1 --model qwen             1번 질문의 한국어 문장으로 (--lang 기본 ko)
  .venv\\Scripts\\python search.py "아무 문장" --model e5      자유 질문 (번호가 없으면 판정하지 않음)
--filter 를 붙이면 쇼노트로 내용을 확인할 수 없거나 영어가 아닌 에피소드를 뺀다 (textfilter.py).
--filter-skip short 를 더하면 거르기에서 '내용 짧음' 규칙만 끈다(영어 아님은 그대로 뺀다). 보고에서는 따로 칸.
  .venv\\Scripts\\python search.py 1 --lang en --model e5_show --filter --filter-skip short
번호로 고르는 건 Windows 에서 한글 인자가 깨지는 문제를 피하려고. 문장은 RUBRIC.md 에서 읽는다.
"""

import argparse
import sys

import mixdb
from embedding import encode_queries, get_spec, load_model
import textfilter
from evaluation import load_rubric, search_with_vector


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("question", help="RUBRIC.md 질문 번호 또는 문장")
    ap.add_argument("--model", required=True, help="e5 | qwen | e5_show")
    ap.add_argument("--lang", choices=["ko", "en"], default="ko", help="질문 방식")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--filter", action="store_true", help="내용 확인 불가·영어 아님 에피소드 빼기")
    ap.add_argument("--filter-skip", choices=textfilter.REASONS, help="--filter 에서 끌 규칙 하나")
    ap.add_argument("--db", default="podcast")
    args = ap.parse_args(argv)
    if args.filter_skip and not args.filter:
        ap.error("--filter-skip 은 --filter 와 함께")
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
        mixdb.ensure_schema(conn)  # eval_runs.filtered 같은 새 칸이 없으면 만든다
        missing = mixdb.count_missing(conn, spec)
        if missing:
            print(f"주의: {spec.key} 벡터가 없는 에피소드 {missing}개는 검색에서 빠집니다")
        skip = (args.filter_skip,) if args.filter_skip else ()
        exclude = textfilter.excluded_episodes(conn, skip) if args.filter else None
        if exclude is not None:
            print(f"거르기: {len(exclude)}개 뺌" + (f" ({args.filter_skip} 규칙 끔)" if skip else ""))
        run_id, rows = search_with_vector(conn, spec, qvec, text, args.top, args.lang, no, exclude,
                                          filter_skip=args.filter_skip)
    head = f"{no}번" if no else "자유 질문(판정 안 함)"
    tag = (" 거름" + (f"({args.filter_skip} 끔)" if args.filter_skip else "")) if args.filter else ""
    print(f"{head} [{args.lang}{tag}] {text}  (모델 {spec.key}, run {run_id})")
    for rank, _eid, show, title, sim in rows:
        print(f"{rank:>2}. [{sim:.3f}] {show} — {title}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
