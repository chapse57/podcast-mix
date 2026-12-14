"""질문 하나 바로 묻기 / 상태 보기 (진우가 실행. 진짜 LLM 을 부른다).

  .venv\\Scripts\\python -m service "잠이 안 올 때 들을 만한 이야기" [--limit 5] [--db podcast]
  .venv\\Scripts\\python -m service --health

결과는 약속 a 모양 JSON 을 그대로 찍는다. 기록은 mix.service_runs 에 남는다.
"""

import argparse
import json
import logging
import os
import sys


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m service")
    ap.add_argument("question", nargs="?", help="한국어 질문")
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--db", help="검색·기록 DB (기본: 환경 변수 SERVICE_DB, 없으면 podcast)")
    ap.add_argument("--health", action="store_true", help="DB 접속·모델 설정 상태만 본다")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="[service] %(message)s", stream=sys.stderr)
    if args.db:
        os.environ["SERVICE_DB"] = args.db   # 이 프로세스 안에서만

    from service import pipeline
    from service.app import check_db

    if args.health:
        llm = pipeline.default_llm()
        key_ok, where = llm.key_status()
        db = os.environ.get(pipeline.DB_ENV, pipeline.DEFAULT_DB)
        out = {"db": {"name": db, **check_db(db)}, "llm": {"model": llm.model, "key": key_ok, "key_source": where}}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if out["db"]["ok"] and key_ok else 1
    if not args.question:
        ap.error("질문을 주거나 --health")
    try:
        result = pipeline.ask(args.question, args.limit)
    except ValueError as e:
        ap.error(str(e))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["error"] is None else 1


if __name__ == "__main__":
    sys.exit(main())
