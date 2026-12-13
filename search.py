"""질문으로 에피소드를 찾고 mix.eval_runs 에 남긴다.

사용: .venv\\Scripts\\python search.py "질문" --model e5|qwen [--top 5] [--mode ko|en]
"""

import argparse
import sys

import mixdb
from embedding import encode_queries, get_spec, load_model
from evaluation import search_with_vector


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("question")
    ap.add_argument("--model", required=True, help="e5 | qwen")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--mode", choices=["ko", "en"], default="ko", help="질문 방식 (기록용)")
    ap.add_argument("--db", default="podcast")
    args = ap.parse_args(argv)
    spec = get_spec(args.model)
    model = load_model(spec)
    qvec = encode_queries(model, spec, [args.question])[0]
    with mixdb.connect(args.db) as conn:
        missing = mixdb.count_missing(conn, spec)
        if missing:
            print(f"주의: {spec.key} 벡터가 없는 에피소드 {missing}개는 검색에서 빠집니다")
        run_id, rows = search_with_vector(conn, spec, qvec, args.question, args.top, args.mode)
    print(f"질문: {args.question}  (모델 {spec.key}, run {run_id})")
    for rank, _eid, show, title, sim in rows:
        print(f"{rank:>2}. [{sim:.3f}] {show} — {title}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
