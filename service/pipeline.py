"""ask(): 한국어 질문 하나 → 약속 a 모양의 dict (PARALLEL.md 2회차).

흐름
1. LLM 이 한국어 질문을 영어 검색어 1~3개로 바꾼다
2. 검색어마다 mcp_server.searcher 로 찾는다(e5 + 거르기 v2, 읽기 전용 계정). 합친 순서 = 검색어 순서, 그 안은 순위 순, 중복은 처음 것만
3. LLM 이 후보 안에서 limit 개까지 고르고, 쇼노트에 있는 내용으로만 한국어 소개와 근거 문장을 쓴다
4. 코드가 다시 거른다(LLM 을 믿지 않는다): 후보 밖 id, 같은 id 두 번, 한 채널 3개째, limit 넘침은 버린다.
   근거 문장은 LLM 에 보여 준 쇼노트에 그대로 있는 것만 남기고(지운 문장은 log.info), 남은 근거가 0개면
   그 추천을 버린다("근거 없음"). 채널·제목은 검색 결과 값으로 채운다
5. 기록: mix.service_runs 한 줄(성공·실패 모두). 기록이 실패해도 답은 돌려주고 error 에 적지 않는다(로그만)

실패해도 예외를 던지지 않고 error 를 채워 돌려준다. 예외는 입력이 잘못됐을 때(limit 범위, 빈 질문)의 ValueError 뿐.
"""

import json
import logging
import os
import re
import threading
import time
import uuid

import psycopg

import mixdb
import textfilter
from mcp_server import searcher as ms
from service.llm import AnthropicLLM, LLMError

log = logging.getLogger("service")

DB_ENV = "SERVICE_DB"           # 검색·기록할 DB. 기본 podcast. 시험은 시험 DB 를 직접 넘긴다
DEFAULT_DB = "podcast"
SEARCH_MODEL = "e5"             # 약속 b search_model
PER_QUERY = ms.MAX_LIMIT        # 검색어 하나당 후보 수 (searcher 상한 10)
MAX_QUERIES = 3
MAX_PER_CHANNEL = 2
SHOWNOTE_CHARS = 1200           # LLM 에 보여 줄 쇼노트 길이(홍보·링크 문장 뺀 것)
MAX_EVIDENCE = 3

QUERY_SCHEMA = {
    "type": "object",
    "properties": {"queries": {"type": "array", "items": {"type": "string"}}},
    "required": ["queries"],
    "additionalProperties": False,
}

PICK_SCHEMA = {
    "type": "object",
    "properties": {
        "picks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "episode_id": {"type": "integer"},
                    "intro_ko": {"type": "string"},
                    "evidence": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["episode_id", "intro_ko", "evidence"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["picks"],
    "additionalProperties": False,
}

QUERY_SYSTEM = """You turn a Korean listener's request into English search queries for a podcast episode search engine.
The engine embeds each query and finds episodes whose title and show notes are semantically close.
Write 1 to 3 short English queries (a natural sentence or phrase each) that describe the episode content the
listener wants. Use one query when the request is focused; add more only for genuinely different angles.
Return JSON: {"queries": [...]}."""

PICK_SYSTEM = """You recommend podcast episodes to a Korean listener. You get the listener's request and a numbered
list of candidate episodes (episode_id, channel, title, show notes).
Rules:
- Choose only from the candidates, by their episode_id. Never invent an episode.
- Choose at most {limit} episodes that truly fit the request, best first. At most 2 from the same channel.
  If fewer than {limit} fit, return fewer (even zero). Do not pad with weak matches.
- intro_ko: 1-2 Korean sentences saying what the episode covers and why it fits. Use only what the show notes
  say. Do not add facts, names, numbers or claims that are not in the show notes.
- evidence: 1-3 sentences copied exactly, character for character, from that episode's show notes, that support
  the intro.
Return JSON: {{"picks": [{{"episode_id": ..., "intro_ko": "...", "evidence": ["..."]}}]}}."""


def check_question(question):
    if not isinstance(question, str) or not question.strip():
        raise ValueError("question 이 비어 있음")
    return question.strip()


_QUOTES = str.maketrans({"\u201c": '"', "\u201d": '"', "\u2018": "'", "\u2019": "'"})   # “ ” ‘ ’ → " '


def _norm(s):
    """비교용: 굽은 따옴표·아포스트로피를 곧은 것으로, 공백 묶기, 대소문자 무시."""
    return re.sub(r"\s+", " ", (s or "").translate(_QUOTES)).strip().casefold()


def clean_queries(raw):
    """LLM 검색어를 다듬는다: 문자열만, 빈 것·중복 빼고 최대 3개."""
    out, seen = [], set()
    for q in raw if isinstance(raw, list) else []:
        if isinstance(q, str) and q.strip() and _norm(q) not in seen:
            seen.add(_norm(q))
            out.append(q.strip())
    return out[:MAX_QUERIES]


def merge_results(result_lists):
    """검색어별 결과를 합친다. 순서는 검색어 순 → 순위 순, 같은 에피소드는 처음 나온 것만."""
    merged, seen = [], set()
    for results in result_lists:
        for r in results:
            if r["episode_id"] not in seen:
                seen.add(r["episode_id"])
                merged.append(r)
    return merged


def filter_picks(raw_picks, candidates, shownotes, limit):
    """LLM 이 낸 picks 를 코드로 거른다. candidates: {episode_id: 검색 결과}. 버린 것은 (id, 이유) 목록으로."""
    picks, dropped, per_channel = [], [], {}
    for p in raw_picks if isinstance(raw_picks, list) else []:
        eid = p.get("episode_id") if isinstance(p, dict) else None
        if isinstance(eid, bool) or not isinstance(eid, int) or eid not in candidates:
            dropped.append((eid, "후보 밖"))
            continue
        if any(x["episode_id"] == eid for x in picks):
            dropped.append((eid, "중복"))
            continue
        cand = candidates[eid]
        if per_channel.get(cand["channel"], 0) >= MAX_PER_CHANNEL:
            dropped.append((eid, "한 채널 3개째"))
            continue
        if len(picks) >= limit:
            dropped.append((eid, "limit 넘침"))
            continue
        intro = p.get("intro_ko")
        if not isinstance(intro, str) or not intro.strip():
            dropped.append((eid, "소개 없음"))
            continue
        note_text = _norm(shownotes.get(eid, ""))
        evidence = []
        for s in p.get("evidence") if isinstance(p.get("evidence"), list) else []:
            if not isinstance(s, str) or not s.strip() or s.strip() in evidence:
                continue
            if _norm(s) in note_text:
                evidence.append(s.strip())
            else:
                log.info("쇼노트에 없는 근거 문장 지움 (episode_id %s): %s", eid, s.strip())
        if not evidence:
            dropped.append((eid, "근거 없음"))
            continue
        per_channel[cand["channel"]] = per_channel.get(cand["channel"], 0) + 1
        picks.append({"episode_id": eid, "channel": cand["channel"], "title": cand["title"],
                      "intro_ko": intro.strip(), "evidence": evidence[:MAX_EVIDENCE]})
    return picks, dropped


def make_note(n_picks, limit, n_candidates):
    if n_candidates == 0:
        return "검색 결과가 없습니다"
    if n_picks == 0:
        return "질문에 맞는 후보를 찾지 못했습니다"
    if n_picks < limit:
        return f"좋은 후보가 {n_picks}개뿐입니다"
    return None


def fetch_shownotes(searcher, episode_ids, chars=SHOWNOTE_CHARS):
    """후보 쇼노트(홍보·링크 문장 뺀 앞부분). 검색과 같은 읽기 전용 접속."""
    conn = searcher.conn()
    rows = conn.execute("select episode_id, description_text from public.episodes where episode_id = any(%s)",
                        (list(episode_ids),)).fetchall()
    return {eid: ms.snippet(desc, chars=chars) for eid, desc in rows}


def candidate_block(merged, shownotes):
    items = [{"episode_id": r["episode_id"], "channel": r["channel"], "title": r["title"],
              "show_notes": shownotes.get(r["episode_id"], r.get("snippet", ""))} for r in merged]
    return json.dumps(items, ensure_ascii=False, indent=1)


def empty_result(run_id, question, model):
    return {"run_id": str(run_id), "question": question, "search_queries": [], "candidates": [], "picks": [],
            "note": None, "elapsed_ms": 0, "model": model, "tokens": {"input": 0, "output": 0}, "error": None}


def _db_error(e):
    first = str(e).strip().splitlines()[0] if str(e).strip() else ""
    kind = "접속 실패" if isinstance(e, psycopg.OperationalError) else type(e).__name__
    return f"db: {kind} {first[:200]}".rstrip()


# ---- 기록 -----------------------------------------------------------------

INSERT_SQL = """insert into mix.service_runs (run_id, question, search_queries, candidates, picks, note, elapsed_ms,
                    model, input_tokens, output_tokens, search_model, filter_version, snapshot_id, error)
                values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"""


def record_run(result, meta, db=None):
    """mix.service_runs 에 한 줄. podcast 계정(mixdb.connect 기본). 실패하면 False 와 로그 한 줄."""
    try:
        with mixdb.connect(db or os.environ.get(DB_ENV, DEFAULT_DB)) as conn:
            conn.execute(INSERT_SQL, (
                result["run_id"], result["question"], json.dumps(result["search_queries"], ensure_ascii=False),
                result["candidates"], json.dumps(result["picks"], ensure_ascii=False), result["note"],
                result["elapsed_ms"], result["model"], result["tokens"]["input"], result["tokens"]["output"],
                meta.get("search_model"), meta.get("filter_version"), meta.get("snapshot_id"), result["error"]))
        return True
    except Exception as e:  # noqa: BLE001 — 기록 실패는 답을 막지 않는다
        log.warning("service_runs 기록 실패 (run_id %s): %s: %s", result.get("run_id"), type(e).__name__,
                    str(e).strip().splitlines()[0] if str(e).strip() else "")
        return False


# ---- 기본 부품 (한 프로세스에서 한 번만 만든다) ------------------------------

_defaults = {}
_defaults_lock = threading.Lock()


def default_llm():
    with _defaults_lock:
        if "llm" not in _defaults:
            _defaults["llm"] = AnthropicLLM()
        return _defaults["llm"]


def default_searcher():
    with _defaults_lock:
        if "searcher" not in _defaults:
            _defaults["searcher"] = ms.Searcher(dbname=os.environ.get(DB_ENV, DEFAULT_DB))
        return _defaults["searcher"]


# ---- ask ------------------------------------------------------------------

def ask(question: str, limit: int = 5, *, llm=None, searcher=None, recorder=None) -> dict:
    """약속 a. llm·searcher·recorder 는 시험에서 갈아 끼운다(기본: 진짜 LLM, 기본 DB 검색, service_runs 기록)."""
    ms.check_limit(limit)
    question = check_question(question)
    llm = llm or default_llm()
    searcher = searcher or default_searcher()
    recorder = recorder or record_run
    t0 = time.perf_counter()
    result = empty_result(uuid.uuid4(), question, getattr(llm, "model", "unknown"))
    meta = {"search_model": SEARCH_MODEL, "filter_version": textfilter.VERSION, "snapshot_id": None}
    tok = [0, 0]

    def add(reply_or_tokens):
        i, o = (reply_or_tokens.input_tokens, reply_or_tokens.output_tokens) \
            if hasattr(reply_or_tokens, "input_tokens") else reply_or_tokens
        tok[0] += i
        tok[1] += o

    try:
        _run(question, limit, llm, searcher, result, meta, add)
    except LLMError as e:
        add(e.tokens)
        result["error"] = str(e) if str(e).startswith("llm:") else f"llm: {e}"
    except psycopg.Error as e:
        result["error"] = _db_error(e)
    except Exception as e:  # noqa: BLE001 — 약속: 실패해도 예외를 던지지 않는다
        log.exception("ask 실패 (run_id %s)", result["run_id"])
        result["error"] = f"{result.pop('_stage', 'service')}: {type(e).__name__}: {str(e)[:200]}"
    result.pop("_stage", None)
    result["tokens"] = {"input": tok[0], "output": tok[1]}
    result["elapsed_ms"] = int((time.perf_counter() - t0) * 1000)
    recorder(result, meta)
    return result


def _run(question, limit, llm, searcher, result, meta, add):
    result["_stage"] = "llm"
    reply = llm.json("검색어 만들기", QUERY_SYSTEM, f"Listener's request (Korean):\n{question}", QUERY_SCHEMA)
    add(reply)
    queries = clean_queries(reply.data.get("queries"))
    if not queries:
        raise LLMError("llm: 검색어를 만들지 못함")
    result["search_queries"] = queries

    result["_stage"] = "search"
    merged = merge_results([searcher.search(q, PER_QUERY) for q in queries])
    result["candidates"] = [r["episode_id"] for r in merged]
    try:
        meta["snapshot_id"] = mixdb.latest_snapshot_id(searcher.conn())
    except Exception as e:  # noqa: BLE001 — 기록 칸 하나라 답을 막지 않는다
        log.warning("snapshot_id 못 읽음: %s", e)
    if not merged:
        result["note"] = make_note(0, limit, 0)
        return
    shownotes = fetch_shownotes(searcher, result["candidates"])

    result["_stage"] = "llm"
    user = (f"Listener's request (Korean):\n{question}\n\n"
            f"Candidates ({len(merged)}):\n{candidate_block(merged, shownotes)}")
    reply = llm.json("고르기", PICK_SYSTEM.format(limit=limit), user, PICK_SCHEMA)
    add(reply)
    picks, dropped = filter_picks(reply.data.get("picks"), {r["episode_id"]: r for r in merged}, shownotes, limit)
    if dropped:
        log.info("LLM picks 중 버림 (run_id %s): %s", result["run_id"], dropped)
    result["picks"] = picks
    result["note"] = make_note(len(picks), limit, len(merged))
