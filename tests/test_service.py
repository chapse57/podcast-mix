"""RAG 서비스(service/) 시험. 진짜 LLM 은 부르지 않는다(약속 c) — 가짜 LLM·가짜 클라이언트로 한다.

- 키: 환경 변수 먼저, 없으면 SERVICE_ENV_FILE 의 그 한 줄만. os.environ 에 넣지 않는다. 없으면 'llm: API 키 없음'
- AnthropicLLM: 구조화 출력 요청, 토큰, 거절·잘림·JSON 아님·시간 초과·접속 실패·API 오류를 'llm: ...' 로
- ask: 약속 a 모양(칸 이름 그대로), 검색어별 결과 합치기, LLM 을 믿지 않는 거르기(후보 밖·중복·한 채널 3개째·limit),
  근거 문장은 쇼노트에 그대로 있는 것만(굽은 따옴표 같게), 근거 0개 추천은 버림, note, 토큰 합, 실패해도 예외 없이 error, 기록 실패해도 답, limit 1~10
- FastAPI: POST /ask 200·422, LLM 실패도 200 + error, GET /health 200·503, 뜰 때 검색 준비(준비 전·실패면 503 + 이유,
  걸린 초를 로그에), 가짜 searcher 면 진짜 모델을 부르지 않음, 동시에 와도 모델은 한 번만
- DB 재시작(연결이 서버 쪽에서 끊김): 한 번만 다시 연결해 다시 검색
- 시험 DB(PODCAST_TEST_DB): 진짜 Searcher(가짜 벡터) + 가짜 LLM 으로 ask → mix.service_runs 한 줄이 답과 같다
"""

import contextlib
import io
import json
import logging
import os
import shutil
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import anthropic
import httpx2
import psycopg
from fastapi.testclient import TestClient

from tests.pgtest import (DUMP_DIR, SOURCE_DB, TEST_DB, check_container, counts_of, dump_name, fresh_mix_db,
                          make_src_dump)
from tests.test_embed import fake_encoder

import migrate_service  # noqa: E402
import mixdb  # noqa: E402
import textfilter  # noqa: E402
from embedding import MODELS  # noqa: E402
from mcp_server import searcher as ms  # noqa: E402
from service import llm as sl  # noqa: E402
from service import pipeline as sp  # noqa: E402
from service.app import create_app  # noqa: E402

RESULT_KEYS = {"run_id", "question", "search_queries", "candidates", "picks", "note", "elapsed_ms", "model",
               "tokens", "error"}
PICK_KEYS = {"episode_id", "channel", "title", "intro_ko", "evidence"}
E5 = MODELS["e5-small"]
SRC_DUMP = DUMP_DIR / dump_name("test-service-src.dump")
CLOSED_PORT = {"PGHOST": "127.0.0.1", "PGPORT": "1"}   # 아무도 안 듣는 포트: DB 꺼짐 흉내


# ---- 가짜 부품 --------------------------------------------------------------

class FakeLLM:
    """정해 둔 답을 차례로 준다. 답이 예외면 던지고, 함수면 user 글을 넣어 부른다. 부른 것을 기록한다."""

    model = "fake-llm"

    def __init__(self, *replies, tokens=(10, 3)):
        self.replies, self.tokens, self.calls = list(replies), tokens, []

    def json(self, task, system, user, schema):
        self.calls.append({"task": task, "system": system, "user": user, "schema": schema})
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return sl.Reply(r(user) if callable(r) else r, *self.tokens)

    def key_status(self):
        return True, "가짜"


def candidates_in(user):
    """고르기 요청 글에서 LLM 에 보여 준 후보 목록을 꺼낸다."""
    return json.loads(user.split("):\n", 2)[-1])


class FakeConn:
    def __init__(self, notes, snapshot=7):
        self.notes, self.snapshot = notes, snapshot

    def execute(self, sql, params=()):
        if "max(id)" in sql:
            return SimpleNamespace(fetchone=lambda: (self.snapshot,))
        ids = params[0]
        return SimpleNamespace(fetchall=lambda: [(i, self.notes[i]) for i in ids if i in self.notes])


class StubSearcher:
    """검색어마다 정해 둔 결과. 채널·제목·쇼노트는 episode_id 로 만든다."""

    def __init__(self, by_query, channels=None, notes=None, error=None):
        self.by_query, self.channels, self.error = by_query, channels or {}, error
        ids = {i for v in by_query.values() for i in v}
        self.notes = notes or {i: f"Episode {i} talks about sleep and calm stories. It has a second sentence {i}."
                               for i in ids}
        self.calls = []

    def search(self, query, limit):
        ms.check_limit(limit)
        self.calls.append((query, limit))
        if self.error:
            raise self.error
        return [{"rank": n, "episode_id": i, "channel": self.channels.get(i, f"ch{i}"), "title": f"title {i}",
                 "snippet": "s", "link": None, "similarity": 0.5}
                for n, i in enumerate(self.by_query.get(query, []), 1)]

    def conn(self):
        return FakeConn(self.notes)


def pick(eid, intro="잠들기 전 듣기 좋은 차분한 이야기", evidence=None):
    return {"episode_id": eid, "intro_ko": intro,
            "evidence": evidence if evidence is not None else [f"Episode {eid} talks about sleep and calm stories."]}


class Records:
    def __init__(self):
        self.rows = []

    def __call__(self, result, meta):
        self.rows.append((json.loads(json.dumps(result)), dict(meta)))


# ---- 키 ---------------------------------------------------------------------

class KeyTests(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env_file = self.tmp / "keys.env"
        patcher = mock.patch.dict(os.environ, {sl.ENV_FILE_ENV: str(self.env_file)})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(sl.KEY_NAME, None)

    def test_reads_only_that_line(self):
        self.env_file.write_text("﻿OTHER=1\n# 주석\nexport ANTHROPIC_API_KEY=\"sk-test-file\"\nPGPASSWORD=x\n",
                                 encoding="utf-8")
        key, where = sl.find_key()
        self.assertEqual(key, "sk-test-file")
        self.assertIn(str(self.env_file), where)
        self.assertNotIn(sl.KEY_NAME, os.environ)           # 환경 변수로 만들지 않는다
        self.assertNotIn("OTHER", os.environ)

    def test_env_var_first(self):
        self.env_file.write_text("ANTHROPIC_API_KEY=sk-file\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {sl.KEY_NAME: "sk-env"}):
            self.assertEqual(sl.find_key(), ("sk-env", "환경 변수"))

    def test_missing(self):
        self.assertEqual(sl.find_key()[0], None)               # 파일 없음
        self.env_file.write_text("ANTHROPIC_API_KEY=\nOTHER=1\n", encoding="utf-8")
        self.assertEqual(sl.find_key()[0], None)               # 빈 값
        llm = sl.AnthropicLLM(model="m")
        self.assertEqual(llm.key_status()[0], False)
        with self.assertRaises(sl.LLMError) as cm:
            llm.client()
        self.assertTrue(str(cm.exception).startswith("llm: API 키 없음"))

    def test_key_goes_to_client_not_environ(self):
        self.env_file.write_text("ANTHROPIC_API_KEY=sk-test-client\n", encoding="utf-8")
        client = sl.AnthropicLLM(model="m").client()
        self.assertEqual(client.api_key, "sk-test-client")
        self.assertNotIn(sl.KEY_NAME, os.environ)

    def test_key_source_stays_after_first_question(self):
        """첫 질문으로 클라이언트를 만든 뒤에도 /health 의 key_source 는 실제 키 출처(예전엔 '주어진 클라이언트')."""
        self.env_file.write_text("ANTHROPIC_API_KEY=sk-test-client\n", encoding="utf-8")
        llm = sl.AnthropicLLM(model="m")
        before = llm.key_status()
        llm.client()
        self.assertEqual(llm.key_status(), before)
        self.assertIn(str(self.env_file), before[1])
        with mock.patch.dict(os.environ, {sl.KEY_NAME: "sk-env"}):
            self.assertEqual(llm.key_status(), (True, "환경 변수"))
        self.env_file.unlink()                                   # 파일이 사라져도 만든 클라이언트는 키를 들고 있다
        ok, where = llm.key_status()
        self.assertTrue(ok)
        self.assertIn(str(self.env_file), where)
        self.assertIn("지금은 없음", where)
        self.assertEqual(sl.AnthropicLLM(model="m", client=object()).key_status(), (True, "주어진 클라이언트"))

    def test_model_setting(self):
        with mock.patch.dict(os.environ, {sl.MODEL_ENV: ""}):
            self.assertEqual(sl.model_name(), "claude-haiku-5-5")
        with mock.patch.dict(os.environ, {sl.MODEL_ENV: "claude-sonnet-5-5"}):
            self.assertEqual(sl.AnthropicLLM().model, "claude-sonnet-5-5")

    def test_default_env_file_is_main_folder(self):
        # 서비스 전용 키 파일: 원래 폴더 secrets/anthropic.env (DB용 .env 가 아니다)
        self.assertEqual(sl.DEFAULT_ENV_FILE.parent.parent.name, "podcast-dev")
        self.assertEqual(sl.DEFAULT_ENV_FILE.parent.name, "secrets")
        self.assertEqual(sl.DEFAULT_ENV_FILE.name, "anthropic.env")


# ---- AnthropicLLM (가짜 클라이언트) ---------------------------------------------

def _req():
    return httpx2.Request("POST", "https://api.invalid/v1/messages")


class FakeMessages:
    def __init__(self, outcome):
        self.outcome, self.kwargs = outcome, None

    def create(self, **kwargs):
        self.kwargs = kwargs
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def response(text, stop="end_turn", usage=(120, 40)):
    return SimpleNamespace(content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)],
                           stop_reason=stop, usage=SimpleNamespace(input_tokens=usage[0], output_tokens=usage[1]))


class AnthropicLLMTests(unittest.TestCase):

    def llm(self, outcome):
        msgs = FakeMessages(outcome)
        return sl.AnthropicLLM(model="claude-haiku-5-5", client=SimpleNamespace(messages=msgs), timeout=5), msgs

    def test_success(self):
        llm, msgs = self.llm(response('{"queries": ["calm sleep stories"]}'))
        reply = llm.json("검색어 만들기", "sys", "user", sp.QUERY_SCHEMA)
        self.assertEqual(reply.data, {"queries": ["calm sleep stories"]})
        self.assertEqual((reply.input_tokens, reply.output_tokens), (120, 40))
        self.assertEqual(msgs.kwargs["model"], "claude-haiku-5-5")
        self.assertEqual(msgs.kwargs["output_config"], {"format": {"type": "json_schema", "schema": sp.QUERY_SCHEMA}})
        self.assertEqual(msgs.kwargs["messages"], [{"role": "user", "content": "user"}])
        self.assertNotIn("thinking", msgs.kwargs)    # Haiku 5.5 기본(adaptive)을 그대로 쓴다

    def assert_llm_error(self, outcome, starts):
        llm, _ = self.llm(outcome)
        with self.assertRaises(sl.LLMError) as cm:
            llm.json("고르기", "s", "u", sp.PICK_SCHEMA)
        self.assertTrue(str(cm.exception).startswith(starts), str(cm.exception))
        return cm.exception

    def test_failures(self):
        e = self.assert_llm_error(response("", stop="refusal", usage=(5, 0)), "llm: 답하기를 거절함")
        self.assertEqual(e.tokens, (5, 0))
        self.assert_llm_error(response('{"picks": [', stop="max_tokens"), "llm: 답이 길이 한도에서 잘림")
        self.assert_llm_error(response("not json"), "llm: 답이 JSON 이 아님")
        self.assert_llm_error(response("[1, 2]"), "llm: 답 모양이 이상함")
        self.assert_llm_error(anthropic.APITimeoutError(request=_req()), "llm: 시간 초과 (고르기, 5초)")
        self.assert_llm_error(anthropic.APIConnectionError(request=_req()), "llm: 접속 실패")
        res = httpx2.Response(500, request=_req())
        self.assert_llm_error(anthropic.InternalServerError("boom", response=res, body=None), "llm: API 오류 500")
        res = httpx2.Response(401, request=_req())
        self.assert_llm_error(anthropic.AuthenticationError("no", response=res, body=None), "llm: 인증 실패")


# ---- ask (가짜 LLM + 가짜 검색) ----------------------------------------------------

class AskTests(unittest.TestCase):

    def ask(self, llm, searcher, question="잠이 안 올 때 들을 만한 이야기", limit=5):
        rec = Records()
        result = sp.ask(question, limit, llm=llm, searcher=searcher, recorder=rec)
        self.assertEqual(set(result), RESULT_KEYS)
        json.dumps(result)                                       # 그대로 JSON 이 된다
        uuid.UUID(result["run_id"])
        self.assertEqual(len(rec.rows), 1)                       # 성공·실패 모두 한 줄
        self.assertEqual(rec.rows[0][0], result)
        self.meta = rec.rows[0][1]
        return result

    def test_happy_path(self):
        s = StubSearcher({"calm sleep stories": [1, 2, 3], "bedtime podcast": [3, 4]})
        llm = FakeLLM({"queries": ["calm sleep stories", " bedtime podcast ", "calm sleep stories", ""]},
                      {"picks": [pick(4), pick(1)]})
        r = self.ask(llm, s)
        self.assertEqual(r["search_queries"], ["calm sleep stories", "bedtime podcast"])  # 다듬고 중복 빼기
        self.assertEqual(s.calls, [("calm sleep stories", 10), ("bedtime podcast", 10)])
        self.assertEqual(r["candidates"], [1, 2, 3, 4])           # 검색어 순 → 순위 순, 중복은 처음 것
        self.assertEqual([p["episode_id"] for p in r["picks"]], [4, 1])   # LLM 이 고른 순서
        self.assertEqual(set(r["picks"][0]), PICK_KEYS)
        self.assertEqual((r["picks"][0]["channel"], r["picks"][0]["title"]), ("ch4", "title 4"))
        self.assertEqual(r["note"], "좋은 후보가 2개뿐입니다")
        self.assertEqual(r["tokens"], {"input": 20, "output": 6})  # 두 번 부른 것의 합
        self.assertEqual(r["model"], "fake-llm")
        self.assertIsNone(r["error"])
        self.assertGreaterEqual(r["elapsed_ms"], 0)
        self.assertEqual(self.meta, {"search_model": "e5", "filter_version": textfilter.VERSION, "snapshot_id": 7})
        shown = [c["episode_id"] for c in candidates_in(llm.calls[1]["user"])]
        self.assertEqual(shown, [1, 2, 3, 4])                     # LLM 에는 후보 전부를 쇼노트와 함께
        self.assertIn("잠이 안 올 때", llm.calls[1]["user"])
        self.assertIn("at most 5", llm.calls[1]["system"])

    def test_llm_is_not_trusted(self):
        chans = {1: "A", 2: "A", 3: "A", 4: "B", 5: "C", 6: "D", 7: "E"}
        s = StubSearcher({"q": [1, 2, 3, 4, 5, 6, 7]}, channels=chans)
        raw = [pick(999), pick(1), pick(1), pick(2), pick(3), pick("4"), pick(True), pick(4, intro="  "),
               pick(5), pick(6), pick(7)]
        r = self.ask(FakeLLM({"queries": ["q"]}, {"picks": raw}), s, limit=4)
        self.assertEqual([p["episode_id"] for p in r["picks"]], [1, 2, 5, 6])  # 후보 밖·중복·A 3개째·이상한 id·빈 소개·넘침
        self.assertTrue(set(p["episode_id"] for p in r["picks"]) <= set(r["candidates"]))
        self.assertIsNone(r["note"])                               # limit 을 채움

    def test_evidence_must_be_in_shownotes(self):
        notes = {1: "Sleep  well tonight.\nWe read a calm story about the sea. Sponsor text is removed."}
        s = StubSearcher({"q": [1]}, notes=notes)
        ev = ["We read a calm story about the sea.", "sleep well tonight.", "We interviewed a famous doctor.",
              "We read a calm story about the sea."]
        r = self.ask(FakeLLM({"queries": ["q"]}, {"picks": [pick(1, evidence=ev)]}), s)
        self.assertEqual(r["picks"][0]["evidence"], ["We read a calm story about the sea.", "sleep well tonight."])

    def test_no_evidence_pick_is_dropped(self):
        """run 6478801e 모양: 4개 중 1개는 근거가 []로 남음 → 그 추천을 버리고 이유·지운 문장을 log 에."""
        chans = {1: "Dry Bar", 2: "Dry Bar", 3: "Clean", 4: "Clean"}
        s = StubSearcher({"q": [1, 2, 3, 4]}, channels=chans)
        raw = [pick(1), pick(2, evidence=["Wes Austin talks about weird patents."]), pick(3), pick(4),
               pick(1, evidence=[])]                               # 중복이라 먼저 버림(이유 중복)
        with self.assertLogs("service", "INFO") as logs:
            r = self.ask(FakeLLM({"queries": ["q"]}, {"picks": raw}), s, limit=5)
        self.assertEqual([p["episode_id"] for p in r["picks"]], [1, 3, 4])
        self.assertTrue(all(p["evidence"] for p in r["picks"]))
        self.assertEqual(r["note"], "좋은 후보가 3개뿐입니다")         # 지금 note 규칙 그대로
        text = "\n".join(logs.output)
        self.assertIn("(2, '근거 없음')", text)
        self.assertIn("episode_id 2", text)
        self.assertIn("Wes Austin talks about weird patents.", text)

    def test_evidence_empty_list_dropped_and_slot_freed(self):
        """evidence 가 [] 이면 버리고, 그 자리(채널·limit)는 다음 추천이 쓴다."""
        s = StubSearcher({"q": [1, 2, 3]}, channels={1: "A", 2: "A", 3: "A"})
        r = self.ask(FakeLLM({"queries": ["q"]}, {"picks": [pick(1, evidence=[]), pick(2), pick(3)]}), s, limit=2)
        self.assertEqual([p["episode_id"] for p in r["picks"]], [2, 3])
        self.assertIsNone(r["note"])
        r = self.ask(FakeLLM({"queries": ["q"]}, {"picks": [pick(1, evidence=[])]}), s)
        self.assertEqual((r["picks"], r["note"]), ([], "질문에 맞는 후보를 찾지 못했습니다"))

    def test_curly_quotes_match(self):
        notes = {1: "It’s a “calm” story. Don't miss ‘the end’."}
        s = StubSearcher({"q": [1]}, notes=notes)
        ev = ["It's a \"calm\" story.", "Don’t miss 'the end'.", "It’s a “calm” story."]
        r = self.ask(FakeLLM({"queries": ["q"]}, {"picks": [pick(1, evidence=ev)]}), s)
        self.assertEqual(r["picks"][0]["evidence"], ev)            # 굽은·곧은 따옴표 어느 쪽이든 통과, 원문 그대로 둠
        self.assertEqual(sp._norm("A“b”‘c’"), "a\"b\"'c'")
        self.assertNotEqual(sp._norm("a´b"), sp._norm("a'b"))  # 다른 비교 규칙은 그대로(´ 는 안 바꿈)

    def test_no_candidates(self):
        llm = FakeLLM({"queries": ["q"]})
        r = self.ask(llm, StubSearcher({"q": []}))
        self.assertEqual((r["candidates"], r["picks"], r["note"], r["error"]), ([], [], "검색 결과가 없습니다", None))
        self.assertEqual(len(llm.calls), 1)                        # 고르기는 부르지 않는다

    def test_nothing_fits(self):
        r = self.ask(FakeLLM({"queries": ["q"]}, {"picks": []}), StubSearcher({"q": [1, 2]}))
        self.assertEqual((r["picks"], r["note"]), ([], "질문에 맞는 후보를 찾지 못했습니다"))

    def test_llm_fails_first(self):
        r = self.ask(FakeLLM(sl.LLMError("llm: 시간 초과 (검색어 만들기, 60초)")), StubSearcher({}))
        self.assertEqual(r["error"], "llm: 시간 초과 (검색어 만들기, 60초)")
        self.assertEqual((r["search_queries"], r["candidates"], r["picks"], r["note"]), ([], [], [], None))
        self.assertEqual(r["tokens"], {"input": 0, "output": 0})
        self.assertIsNone(self.meta["snapshot_id"])

    def test_llm_gives_no_queries(self):
        r = self.ask(FakeLLM({"queries": ["  ", 3]}), StubSearcher({}))
        self.assertEqual(r["error"], "llm: 검색어를 만들지 못함")
        self.assertEqual(r["tokens"], {"input": 10, "output": 3})

    def test_llm_fails_second(self):
        r = self.ask(FakeLLM({"queries": ["q"]}, sl.LLMError("llm: 답하기를 거절함 (고르기)", (7, 1))),
                     StubSearcher({"q": [1, 2]}))
        self.assertEqual(r["error"], "llm: 답하기를 거절함 (고르기)")
        self.assertEqual((r["search_queries"], r["candidates"], r["picks"]), (["q"], [1, 2], []))
        self.assertEqual(r["tokens"], {"input": 17, "output": 4})  # 첫 호출 + 거절된 호출

    def test_db_down(self):
        down = psycopg.OperationalError('connection to server at "127.0.0.1", port 5435 failed: refused\nmore')
        r = self.ask(FakeLLM({"queries": ["q"]}), StubSearcher({}, error=down))
        self.assertTrue(r["error"].startswith("db: 접속 실패 connection to server"), r["error"])
        self.assertNotIn("\n", r["error"])
        self.assertEqual((r["search_queries"], r["candidates"]), (["q"], []))

    def test_other_search_failure(self):
        with self.assertLogs("service", logging.ERROR):
            r = self.ask(FakeLLM({"queries": ["q"]}), StubSearcher({}, error=RuntimeError("모델 파일 없음")))
        self.assertEqual(r["error"], "search: RuntimeError: 모델 파일 없음")

    def test_bad_input_raises(self):
        llm = FakeLLM()
        for bad in (0, 11, True, "5", None):
            with self.assertRaises(ValueError):
                sp.ask("질문", bad, llm=llm, searcher=StubSearcher({}), recorder=Records())
        for q in ("", "   ", None):
            with self.assertRaises(ValueError):
                sp.ask(q, 5, llm=llm, searcher=StubSearcher({}), recorder=Records())
        self.assertEqual(llm.calls, [])

    def test_record_failure_keeps_answer(self):
        s = StubSearcher({"q": [1]})
        with mock.patch.dict(os.environ, CLOSED_PORT), self.assertLogs("service", logging.WARNING) as logs:
            r = sp.ask("질문", 3, llm=FakeLLM({"queries": ["q"]}, {"picks": [pick(1)]}), searcher=s,
                       recorder=lambda res, meta: sp.record_run(res, meta, "podcast_test_service_nowhere"))
        self.assertIsNone(r["error"])                               # 기록 실패는 error 에 적지 않는다
        self.assertEqual([p["episode_id"] for p in r["picks"]], [1])
        self.assertTrue(any("service_runs 기록 실패" in x for x in logs.output), logs.output)


# ---- FastAPI ----------------------------------------------------------------

class AppTests(unittest.TestCase):

    def client(self, llm, searcher, dbname="podcast_test_service_nowhere"):
        self.rec = Records()
        return TestClient(create_app(llm=llm, searcher=searcher, recorder=self.rec, dbname=dbname))

    def test_ask(self):
        c = self.client(FakeLLM({"queries": ["q"]}, {"picks": [pick(2)]}), StubSearcher({"q": [1, 2]}))
        r = c.post("/ask", json={"question": "차분한 이야기", "limit": 3})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(set(body), RESULT_KEYS)
        self.assertEqual(body["picks"][0]["episode_id"], 2)
        self.assertEqual(body, self.rec.rows[0][0])

    def test_default_limit_and_422(self):
        llm = FakeLLM({"queries": ["q"]}, {"picks": []})
        c = self.client(llm, StubSearcher({"q": [1]}))
        self.assertEqual(c.post("/ask", json={"question": "질문"}).status_code, 200)
        self.assertIn("at most 5", llm.calls[1]["system"])
        for body in ({"question": "질문", "limit": 0}, {"question": "질문", "limit": 11}, {"limit": 3},
                     {"question": "  "}, {"question": "질문", "limit": "많이"}):
            self.assertEqual(c.post("/ask", json=body).status_code, 422, body)
        self.assertEqual(len(self.rec.rows), 1)                    # 422 는 기록하지 않는다

    def test_failure_is_200_with_error(self):
        c = self.client(FakeLLM(sl.LLMError("llm: 접속 실패 (검색어 만들기): APIConnectionError")), StubSearcher({}))
        r = c.post("/ask", json={"question": "질문"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["error"], "llm: 접속 실패 (검색어 만들기): APIConnectionError")

    def test_health_db_down(self):
        with mock.patch.dict(os.environ, CLOSED_PORT):
            r = self.client(FakeLLM(), StubSearcher({})).get("/health")
        self.assertEqual(r.status_code, 503)
        body = r.json()
        self.assertFalse(body["ok"])
        self.assertFalse(body["db"]["ok"])
        self.assertIn("OperationalError", body["db"]["error"])
        self.assertEqual(body["llm"], {"model": "fake-llm", "key": True, "key_source": "가짜"})

    def ok_db(self):
        return mock.patch("service.app.check_db", lambda name: {"ok": True, "snapshot_id": 1, "service_runs": True,
                                                                 "error": None})

    def test_health_waits_for_search_warmup(self):
        gate = threading.Event()

        class SlowSearcher(StubSearcher):
            def warm(self):
                gate.wait(10)
                return {"model": 1.5, "filter": 0.5, "excluded": 7}
        app = create_app(llm=FakeLLM(), searcher=SlowSearcher({}), recorder=Records(), dbname="x")
        with self.ok_db(), TestClient(app) as c:
            r = c.get("/health")
            self.assertEqual(r.status_code, 503)
            self.assertEqual(r.json()["search"]["status"], "준비 중")
            self.assertIn("검색 준비 중", r.json()["search"]["reason"])
            with self.assertLogs("service", logging.INFO) as logs:
                gate.set()
                self.assertTrue(app.state.warmup.wait(10))
            r = c.get("/health")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["search"]["timing"], {"model": 1.5, "filter": 0.5, "excluded": 7})
        self.assertRegex("\n".join(logs.output), r"검색 준비 끝 [\d.]+초 \(e5 모델 1.5초, 거르기 목록 0.5초, 뺀 에피소드 7개\)")

    def test_health_warmup_failure(self):
        class BadSearcher(StubSearcher):
            def warm(self):
                raise RuntimeError("모델 파일 없음")
        app = create_app(llm=FakeLLM(), searcher=BadSearcher({}), recorder=Records(), dbname="x")
        with self.ok_db(), self.assertLogs("service", logging.ERROR), TestClient(app) as c:
            self.assertTrue(app.state.warmup.wait(10))
            r = c.get("/health")
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()["search"]["reason"], "검색 준비 실패: RuntimeError: 모델 파일 없음")

    def test_fake_searcher_never_loads_real_model(self):
        def boom(*a, **k):
            raise AssertionError("진짜 모델·기본 searcher 를 불렀다")
        with mock.patch.object(ms, "load_model", boom), mock.patch.object(sp, "default_searcher", boom), \
                self.ok_db():
            app = create_app(llm=FakeLLM({"queries": ["q"]}, {"picks": []}), searcher=StubSearcher({"q": [1]}),
                             recorder=Records(), dbname="x")
            with TestClient(app) as c:
                self.assertTrue(app.state.warmup.wait(10))
                self.assertEqual(c.get("/health").status_code, 200)
                self.assertEqual(c.post("/ask", json={"question": "질문"}).status_code, 200)
        self.assertEqual(app.state.warmup.status, "준비됨")

    def test_model_loaded_once_when_two_questions_come_together(self):
        loads = []

        def slow_load(spec):
            loads.append(spec.name)
            time.sleep(0.3)
            return "모델"
        s = ms.Searcher(dbname="x")
        with mock.patch.object(ms, "load_model", slow_load), \
                mock.patch.object(ms, "encode_queries", lambda model, spec, texts: [[0.1] * 3 for _ in texts]):
            threads = [threading.Thread(target=s.encode, args=(q,)) for q in ("첫 질문", "둘째 질문")]
            for t in threads:
                t.start()
            for t in threads:
                t.join(10)
            self.assertEqual(s.encode("셋째"), [0.1, 0.1, 0.1])
        self.assertEqual(len(loads), 1)

    def test_health_no_key(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        env = {**CLOSED_PORT, sl.ENV_FILE_ENV: str(tmp / "none.env")}
        with mock.patch.dict(os.environ, env):
            os.environ.pop(sl.KEY_NAME, None)
            body = self.client(sl.AnthropicLLM(model="m"), StubSearcher({})).get("/health").json()
        self.assertFalse(body["llm"]["key"])
        self.assertIn("ANTHROPIC_API_KEY 없음", body["llm"]["key_source"])


# ---- 시험 DB ------------------------------------------------------------------

def picks_first_two(user):
    """후보 앞 2개를 고르고 쇼노트 앞부분을 근거로 쓰는 가짜 LLM 답."""
    cands = candidates_in(user)[:2]
    return {"picks": [{"episode_id": c["episode_id"], "intro_ko": "쇼노트 내용 소개",
                       "evidence": [c["show_notes"][:40], "지어낸 문장"]} for c in cands]}


class ServiceDbTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        check_container()
        make_src_dump(SRC_DUMP)
        cls.tmp = Path(tempfile.mkdtemp())
        cls.conn = fresh_mix_db(cls.tmp / "sync.conf", SRC_DUMP, counts_of(SOURCE_DB),
                                dump_name("test-service-1.dump"))
        migrate_service.migrate(cls.conn)
        cls.ids = mixdb.sample_episode_ids(cls.conn, 400, 11)
        mixdb.embed_episodes(cls.conn, E5, fake_encoder(E5.dim), cls.ids, mixdb.latest_snapshot_id(cls.conn))
        cls.encode = staticmethod(fake_encoder(E5.dim, salt="질문"))

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)
        SRC_DUMP.unlink(missing_ok=True)
        for p in DUMP_DIR.glob(dump_name("test-service-*.dump")):
            p.unlink(missing_ok=True)

    def searcher(self):
        s = ms.Searcher(dbname=TEST_DB, encode=self.encode)
        self.addCleanup(s.close)
        return s

    def record(self, result, meta):
        self.assertTrue(sp.record_run(result, meta, TEST_DB))

    def row(self, run_id):
        cur = self.conn.execute("select * from mix.service_runs where run_id = %s", (run_id,))
        cols = [d.name for d in cur.description]
        rows = cur.fetchall()
        self.assertEqual(len(rows), 1)
        return dict(zip(cols, rows[0]))

    def test_ask_records_row(self):
        s = self.searcher()
        llm = FakeLLM({"queries": ["calm stories for sleep", "relaxing bedtime podcast"]}, picks_first_two)
        r = sp.ask("잠이 안 올 때", 5, llm=llm, searcher=s, recorder=self.record)
        self.assertIsNone(r["error"])
        direct = [x["episode_id"] for x in s.search("calm stories for sleep", 10)]
        self.assertEqual(r["candidates"][:10], direct)              # 첫 검색어 결과가 그대로 앞에
        self.assertEqual(len(r["candidates"]), len(set(r["candidates"])))
        self.assertEqual([p["episode_id"] for p in r["picks"]], r["candidates"][:2])
        for p in r["picks"]:
            self.assertEqual(len(p["evidence"]), 1)                 # 지어낸 문장은 빠짐
        row = self.row(r["run_id"])
        self.assertEqual(row["question"], "잠이 안 올 때")
        self.assertEqual(row["search_queries"], r["search_queries"])
        self.assertEqual(row["candidates"], r["candidates"])
        self.assertEqual(row["picks"], r["picks"])
        self.assertEqual((row["note"], row["elapsed_ms"], row["model"]), (r["note"], r["elapsed_ms"], "fake-llm"))
        self.assertEqual((row["input_tokens"], row["output_tokens"]), (20, 6))
        self.assertEqual((row["search_model"], row["filter_version"]), ("e5", textfilter.VERSION))
        self.assertEqual(row["snapshot_id"], mixdb.latest_snapshot_id(self.conn))
        self.assertIsNone(row["error"])
        excluded = textfilter.excluded_episodes(self.conn)
        self.assertFalse(set(r["candidates"]) & set(excluded))      # 거르기 v2 를 썼다

    def test_failure_also_recorded(self):
        r = sp.ask("질문", 3, llm=FakeLLM(sl.LLMError("llm: 시간 초과 (검색어 만들기, 60초)")),
                   searcher=self.searcher(), recorder=self.record)
        row = self.row(r["run_id"])
        self.assertEqual(row["error"], "llm: 시간 초과 (검색어 만들기, 60초)")
        self.assertEqual((row["candidates"], row["picks"], row["snapshot_id"]), ([], [], None))

    def test_db_down_whole_service(self):
        """DB 가 꺼져 있으면 검색도 기록도 실패하지만 예외 없이 error 를 담아 답한다."""
        with mock.patch.dict(os.environ, CLOSED_PORT), self.assertLogs("service", logging.WARNING):
            s = ms.Searcher(dbname=TEST_DB, encode=self.encode)
            r = sp.ask("질문", 3, llm=FakeLLM({"queries": ["q"]}), searcher=s,
                       recorder=lambda res, meta: sp.record_run(res, meta, TEST_DB))
        self.assertTrue(r["error"].startswith("db: 접속 실패"), r["error"])

    def test_db_restart_reconnects_once(self):
        """DB 가 재시작되면(연결이 서버 쪽에서 끊기면) Searcher 가 들고 있던 연결이 죽는다.
        재현: 시험 DB 에서 그 연결의 백엔드를 pg_terminate_backend 로 끊는다. 다음 검색은 한 번만 다시 연결해 성공해야 한다."""
        s = self.searcher()
        before = [x["episode_id"] for x in s.search("calm stories", 3)]
        pid = s.conn().info.backend_pid
        self.assertTrue(self.conn.execute("select pg_terminate_backend(%s)", (pid,)).fetchone()[0])
        connects = []
        real = ms.connect_readonly
        with mock.patch.object(ms, "connect_readonly", side_effect=lambda db=None: connects.append(db) or real(db)):
            with self.assertLogs("service", logging.WARNING) as logs:
                after = [x["episode_id"] for x in s.search("calm stories", 3)]
        self.assertEqual(after, before)
        self.assertEqual(len(connects), 1)                              # 한 번만 다시 연결
        self.assertIn("다시 연결", "\n".join(logs.output))
        self.assertNotEqual(s.conn().info.backend_pid, pid)

    def test_db_down_retry_does_not_loop(self):
        """끊긴 뒤 다시 연결도 실패하면 한 번만 해 보고 그 오류를 낸다(ask 는 error 칸에)."""
        s = self.searcher()
        s.search("calm stories", 3)
        self.conn.execute("select pg_terminate_backend(%s)", (s.conn().info.backend_pid,))
        calls = []

        def down(db=None):
            calls.append(db)
            raise psycopg.OperationalError("connection failed: 꺼짐")
        with mock.patch.object(ms, "connect_readonly", side_effect=down), self.assertLogs("service", logging.WARNING):
            r = sp.ask("질문", 3, llm=FakeLLM({"queries": ["q"]}), searcher=s, recorder=lambda res, meta: None)
        self.assertEqual(len(calls), 1)
        self.assertTrue(r["error"].startswith("db: 접속 실패"), r["error"])

    def test_searcher_warm(self):
        t = self.searcher().warm()
        self.assertEqual(t["excluded"], len(textfilter.excluded_episodes(self.conn)))
        self.assertGreaterEqual(t["model"], 0)
        self.assertGreaterEqual(t["filter"], 0)

    def test_app_with_db(self):
        app = create_app(llm=FakeLLM({"queries": ["calm stories"]}, picks_first_two),
                         searcher=self.searcher(), dbname=TEST_DB)
        c = TestClient(app)
        app.state.warmup.start()
        self.assertTrue(app.state.warmup.wait(60))
        h = c.get("/health")
        self.assertEqual(h.status_code, 200, h.text)
        self.assertEqual(h.json()["db"]["snapshot_id"], mixdb.latest_snapshot_id(self.conn))
        self.assertTrue(h.json()["db"]["service_runs"])
        r = c.post("/ask", json={"question": "차분한 이야기", "limit": 2}).json()
        self.assertIsNone(r["error"])
        self.assertEqual(len(r["picks"]), 2)
        self.assertEqual(self.row(r["run_id"])["picks"], r["picks"])   # 기본 기록기가 시험 DB 에 썼다


if __name__ == "__main__":
    unittest.main()
