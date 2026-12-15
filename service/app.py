"""FastAPI: POST /ask (약속 a 그대로), GET /health (DB 접속·모델 설정 상태).

띄우기: .venv\\Scripts\\python -m uvicorn service.app:app --host 127.0.0.1 --port 8000
- ask 가 실패해도 200 + error 칸(약속 a). 입력이 잘못되면 422(limit 1~10 밖, 빈 질문)
- /health: 모두 괜찮으면 200, DB 접속 실패나 API 키 없음, 검색 준비 전·실패면 503 (몸통은 같은 모양, search 칸에 이유)
- 뜰 때 검색 준비(e5 모델 불러오기, 거르기 목록 계산)를 뒤에서 한 번 하고 걸린 초를 로그에 남긴다.
  가짜 searcher 를 넣으면 그것의 warm() 만 부른다(없으면 바로 준비됨). 진짜 모델은 기본 searcher 일 때만
"""

import contextlib
import logging
import os
import sys
import threading
import time

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import mixdb
from mcp_server import searcher as ms
from service import pipeline


log = logging.getLogger("service")


class Warmup:
    """검색 준비를 한 번만, 뒤에서 한다. status: 준비 전 → 준비 중 → 준비됨 | 실패"""

    def __init__(self, get_searcher):
        self.get_searcher = get_searcher
        self.status, self.error, self.timing = "준비 전", None, None
        self._lock = threading.Lock()
        self._done = threading.Event()

    def start(self):
        with self._lock:
            if self.status != "준비 전":
                return
            self.status = "준비 중"
        threading.Thread(target=self._run, name="search-warmup", daemon=True).start()

    def _run(self):
        t0 = time.perf_counter()
        try:
            searcher = self.get_searcher()
            warm = getattr(searcher, "warm", None)
            self.timing = warm() if callable(warm) else {}
            self.status = "준비됨"
            t = self.timing or {}
            log.info("검색 준비 끝 %.1f초 (e5 모델 %s초, 거르기 목록 %s초, 뺀 에피소드 %s개)",
                     time.perf_counter() - t0, t.get("model", "-"), t.get("filter", "-"), t.get("excluded", "-"))
        except Exception as e:  # noqa: BLE001 — 실패는 /health 로 알린다
            first = str(e).strip().splitlines()[0] if str(e).strip() else ""
            self.error = f"{type(e).__name__}: {first[:200]}"
            self.status = "실패"
            log.error("검색 준비 실패 %.1f초: %s", time.perf_counter() - t0, self.error)
        finally:
            self._done.set()

    def wait(self, timeout=None):
        return self._done.wait(timeout)

    def state(self):
        return {"ready": self.status == "준비됨", "status": self.status, "error": self.error, "timing": self.timing}


def _log_to_stderr():
    """uvicorn 은 service 로거를 설정하지 않아 info 가 버려진다. 아무 설정이 없을 때만 stderr 로 잇는다."""
    if not log.handlers and not logging.getLogger().handlers:
        h = logging.StreamHandler(sys.stderr)
        h.setFormatter(logging.Formatter("[service] %(message)s"))
        log.addHandler(h)
        log.setLevel(logging.INFO)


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
    warmup = Warmup(lambda: searcher or pipeline.default_searcher())

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        _log_to_stderr()
        warmup.start()
        yield

    app = FastAPI(title="podcast-mix service", lifespan=lifespan)
    app.state.warmup = warmup

    def db():
        return dbname or os.environ.get(pipeline.DB_ENV, pipeline.DEFAULT_DB)

    @app.post("/ask")
    def ask(body: AskBody):
        warmup.start()          # lifespan 없이 띄운 경우(시험) 대비. 이미 했으면 아무것도 안 함
        try:
            return pipeline.ask(body.question, body.limit, llm=llm or pipeline.default_llm(),
                                searcher=searcher or pipeline.default_searcher(),
                                recorder=recorder or (lambda r, m: pipeline.record_run(r, m, db())))
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from None

    @app.get("/health")
    def health():
        warmup.start()
        the_llm = llm or pipeline.default_llm()
        key_ok, key_where = the_llm.key_status() if hasattr(the_llm, "key_status") else (True, "가짜")
        dbs = check_db(db())
        search = warmup.state()
        if not search["ready"]:
            search["reason"] = ("검색 준비 중(e5 모델·거르기 목록)" if search["status"] in ("준비 전", "준비 중")
                                else f"검색 준비 실패: {search['error']}")
        body = {"ok": dbs["ok"] and key_ok and search["ready"], "db": {"name": db(), **dbs},
                "llm": {"model": getattr(the_llm, "model", None), "key": key_ok, "key_source": key_where},
                "search": search}
        return JSONResponse(body, status_code=200 if body["ok"] else 503)

    return app


app = create_app()
