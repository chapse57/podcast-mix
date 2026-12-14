"""FastAPI: POST /ask (약속 a 그대로), GET /health (DB 접속·모델 설정 상태).

띄우기: .venv\\Scripts\\python -m uvicorn service.app:app --host 127.0.0.1 --port 8000
- ask 가 실패해도 200 + error 칸(약속 a). 입력이 잘못되면 422(limit 1~10 밖, 빈 질문)
- /health: 모두 괜찮으면 200, DB 접속 실패나 API 키 없음이면 503 (몸통은 같은 모양)
"""

import os

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import mixdb
from mcp_server import searcher as ms
from service import pipeline


class AskBody(BaseModel):
    question: str
    limit: int = ms.DEFAULT_LIMIT


def check_db(dbname):
    """읽기 전용 계정으로 접속해 최신 snapshot 과 service_runs 표가 있는지 본다."""
    try:
        with ms.connect_readonly(dbname) as conn:
            snap = mixdb.latest_snapshot_id(conn)
            has_runs = conn.execute("select to_regclass('mix.service_runs')").fetchone()[0] is not None
        return {"ok": True, "snapshot_id": snap, "service_runs": has_runs, "error": None}
    except Exception as e:  # noqa: BLE001 — 상태 확인은 죽지 않는다
        first = str(e).strip().splitlines()[0] if str(e).strip() else ""
        return {"ok": False, "snapshot_id": None, "service_runs": None, "error": f"{type(e).__name__}: {first[:200]}"}


def create_app(llm=None, searcher=None, recorder=None, dbname=None):
    """시험에서는 가짜 llm·searcher·recorder 와 시험 DB 이름을 넘긴다. 기본은 진짜(처음 쓸 때 만든다)."""
    app = FastAPI(title="podcast-mix service")

    def db():
        return dbname or os.environ.get(pipeline.DB_ENV, pipeline.DEFAULT_DB)

    @app.post("/ask")
    def ask(body: AskBody):
        try:
            return pipeline.ask(body.question, body.limit, llm=llm or pipeline.default_llm(),
                                searcher=searcher or pipeline.default_searcher(),
                                recorder=recorder or (lambda r, m: pipeline.record_run(r, m, db())))
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from None

    @app.get("/health")
    def health():
        the_llm = llm or pipeline.default_llm()
        key_ok, key_where = the_llm.key_status() if hasattr(the_llm, "key_status") else (True, "가짜")
        dbs = check_db(db())
        body = {"ok": dbs["ok"] and key_ok, "db": {"name": db(), **dbs},
                "llm": {"model": getattr(the_llm, "model", None), "key": key_ok, "key_source": key_where}}
        return JSONResponse(body, status_code=200 if body["ok"] else 503)

    return app


app = create_app()
