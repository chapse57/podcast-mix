"""MCP 서버(mcp_server/) 시험.

- limit 범위: 기본 5, 1~10 만 받는다 (MCP 클라이언트를 거쳐서)
- 같은 영어 문장이면 도구 결과와 search.py(--filter, 거르기 v2) 결과의 에피소드 순서가 같다
- 읽기 전용 계정 접속으로는 쓰기가 거부되고, 도구를 불러도 mix.eval_runs 가 늘지 않는다
- 도구를 부르면 calls.log 에 한 줄 생기고, 기록이 실패해도 검색은 그대로 된다
시험 DB(PODCAST_TEST_DB)에서 가짜 벡터로 한다.
"""

import asyncio
import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import psycopg
from mcp import Client

from tests.pgtest import (DUMP_DIR, SOURCE_DB, TEST_DB, check_container, counts_of, dump_name, fresh_mix_db,
                          make_src_dump)
from tests.test_embed import fake_encoder

import evaluation as ev  # noqa: E402
import mixdb  # noqa: E402
import search  # noqa: E402
import textfilter  # noqa: E402
from embedding import MODELS  # noqa: E402
from mcp_server import calllog  # noqa: E402
from mcp_server import searcher as ms  # noqa: E402
from mcp_server.server import build_server  # noqa: E402

SRC_DUMP = DUMP_DIR / dump_name("test-mcp-src.dump")
E5 = MODELS["e5-small"]
RUBRIC = ev.load_rubric()
Q_EN = [RUBRIC.get(n).en for n in (1, 2, 3)]

_LOG_TMP = None


def setUpModule():
    """기본 경로로 만든 서버도 진짜 mcp_server/calls.log 에 쓰지 않게 한다."""
    global _LOG_TMP
    _LOG_TMP = tempfile.mkdtemp()
    os.environ[calllog.LOG_ENV] = str(Path(_LOG_TMP) / "calls.log")


def tearDownModule():
    os.environ.pop(calllog.LOG_ENV, None)
    shutil.rmtree(_LOG_TMP, ignore_errors=True)


def call(server, args):
    async def go():
        async with Client(server) as c:
            return await c.call_tool("search_episodes", args)
    return asyncio.run(go())


class StubSearcher:
    def __init__(self):
        self.calls = []

    def search(self, query, limit):
        ms.check_limit(limit)
        self.calls.append((query, limit))
        return [{"rank": 1, "episode_id": 1}]


class CallLogTests(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.log = self.tmp / "calls.log"

    def lines(self):
        return [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines()]

    def test_one_line_per_call(self):
        stub = StubSearcher()
        stub.search = lambda q, lim: [{"rank": 1, "episode_id": 42, "title": "a"},
                                      {"rank": 2, "episode_id": 7, "title": "b"}]
        server = build_server(stub, log_path=self.log)
        self.assertFalse(call(server, {"query": "I need relationship advice", "limit": 2}).is_error)
        self.assertEqual(len(self.lines()), 1)
        self.assertFalse(call(server, {"query": "관계 조언"}).is_error)
        first, second = self.lines()
        self.assertEqual(set(first), {"time", "query", "limit", "results", "elapsed_ms"})
        self.assertEqual(first["query"], "I need relationship advice")
        self.assertEqual(first["limit"], 2)
        self.assertEqual(first["results"], [{"rank": 1, "episode_id": 42}, {"rank": 2, "episode_id": 7}])
        self.assertIsInstance(first["elapsed_ms"], int)
        self.assertGreaterEqual(first["elapsed_ms"], 0)
        self.assertRegex(first["time"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        self.assertEqual((second["query"], second["limit"]), ("관계 조언", 5))  # 한글 그대로, 기본 limit

    def test_search_error_logged(self):
        def boom(q, lim):
            raise ValueError("query 가 비어 있음")
        stub = StubSearcher()
        stub.search = boom
        r = call(build_server(stub, log_path=self.log), {"query": "   "})
        self.assertTrue(r.is_error)
        (line,) = self.lines()
        self.assertEqual(line["error"], "query 가 비어 있음")
        self.assertNotIn("results", line)

    def test_search_works_when_logging_fails(self):
        bad = self.tmp / "no-such-dir" / "calls.log"   # 폴더가 없어 열 수 없다
        r = call(build_server(StubSearcher(), log_path=bad), {"query": "x", "limit": 3})
        self.assertFalse(r.is_error, r.content)
        self.assertEqual(json.loads(r.content[0].text)["results"], [{"rank": 1, "episode_id": 1}])
        self.assertFalse(bad.exists())
        with mock.patch("builtins.open", side_effect=PermissionError("잠김")):
            r = call(build_server(StubSearcher(), log_path=self.log), {"query": "x"})
        self.assertFalse(r.is_error, r.content)
        self.assertFalse(calllog.record(self.log, "x", 1, object()))  # 이상한 결과여도 예외를 내지 않는다

    def test_default_path_and_gitignored(self):
        with mock.patch.dict(os.environ, {calllog.LOG_ENV: ""}):
            self.assertEqual(calllog.default_path(), Path(ms.__file__).resolve().parent / "calls.log")
        self.assertEqual(build_server(StubSearcher()).log_path, Path(os.environ[calllog.LOG_ENV]))
        root = Path(ms.__file__).resolve().parent.parent
        r = subprocess.run(["git", "check-ignore", "-q", "mcp_server/calls.log"], cwd=root)
        self.assertEqual(r.returncode, 0, "mcp_server/calls.log 가 .gitignore 에 없다")


class LimitTests(unittest.TestCase):

    def test_check_limit(self):
        for ok in (1, 5, 10):
            self.assertEqual(ms.check_limit(ok), ok)
        for bad in (0, -1, 11, 100, True, 2.5, "5", None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                ms.check_limit(bad)

    def test_through_mcp(self):
        stub = StubSearcher()
        server = build_server(stub)
        self.assertFalse(call(server, {"query": "I need relationship advice"}).is_error)
        self.assertFalse(call(server, {"query": "x", "limit": 1}).is_error)
        self.assertFalse(call(server, {"query": "x", "limit": 10}).is_error)
        self.assertEqual([lim for _, lim in stub.calls], [5, 1, 10])  # 안 주면 5
        for bad in (0, 11, -3):
            r = call(server, {"query": "x", "limit": bad})
            self.assertTrue(r.is_error, bad)
            self.assertIn("limit", r.content[0].text)
        self.assertTrue(call(server, {"query": ""}).is_error)
        self.assertEqual(len(stub.calls), 3)  # 범위 밖은 검색까지 가지 않는다

    def test_schema(self):
        async def go():
            async with Client(build_server(StubSearcher())) as c:
                return (await c.list_tools()).tools
        tools = asyncio.run(go())
        self.assertEqual([t.name for t in tools], ["search_episodes"])
        limit = tools[0].input_schema["properties"]["limit"]
        self.assertEqual((limit["minimum"], limit["maximum"], limit["default"]), (1, 10, 5))
        self.assertEqual(tools[0].input_schema["required"], ["query"])


class SnippetTests(unittest.TestCase):

    def test_promo_removed(self):
        desc = ("Every relationship can be improved, if you want it to be. Join me this week as I give you 10 tips "
                "to improve your relationship starting today. Follow us on Instagram: https://instagram.com/x "
                "Use promo code LOVE for 20% off.")
        s = ms.snippet(desc)
        self.assertTrue(s.startswith("Every relationship can be improved"))
        for word in ("instagram", "promo", "http"):
            self.assertNotIn(word, s.lower())

    def test_cut(self):
        s = ms.snippet("word " * 200)
        self.assertLessEqual(len(s), ms.SNIPPET_CHARS + 1)
        self.assertTrue(s.endswith("…"))


class McpDbTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        check_container()
        make_src_dump(SRC_DUMP)
        cls.tmp = Path(tempfile.mkdtemp())
        cls.conn = fresh_mix_db(cls.tmp / "sync.conf", SRC_DUMP, counts_of(SOURCE_DB), dump_name("test-mcp-1.dump"))
        # 거르기에 걸리는 에피소드가 섞이도록 넉넉히 뽑는다
        cls.ids = mixdb.sample_episode_ids(cls.conn, 400, 11)
        mixdb.embed_episodes(cls.conn, E5, fake_encoder(E5.dim), cls.ids, mixdb.latest_snapshot_id(cls.conn))
        cls.encode = staticmethod(fake_encoder(E5.dim, salt="질문"))
        cls.excluded = textfilter.excluded_episodes(cls.conn)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)
        SRC_DUMP.unlink(missing_ok=True)
        for p in DUMP_DIR.glob(dump_name("test-mcp-*.dump")):
            p.unlink(missing_ok=True)

    def searcher(self):
        s = ms.Searcher(dbname=TEST_DB, encode=self.encode)
        self.addCleanup(s.close)
        return s

    def search_py_order(self, text, top):
        """search.py 를 그대로 돌리고(모델만 가짜), 그 실행이 eval_runs 에 남긴 순서를 읽는다."""
        before = self.conn.execute("select coalesce(max(id), 0) from mix.eval_runs").fetchone()[0]
        with mock.patch.object(search, "load_model", lambda spec: None), \
                mock.patch.object(search, "encode_queries", lambda m, spec, qs: self.encode(qs)), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(search.main([text, "--model", "e5", "--lang", "en", "--filter", "--db", TEST_DB,
                                          "--top", str(top)]), 0)
        rows = self.conn.execute(
            "select episode_id, filtered, filter_version from mix.eval_runs where id > %s order by rank",
            (before,)).fetchall()
        self.assertTrue(all(f and v == textfilter.VERSION for _, f, v in rows))
        return [eid for eid, _, _ in rows]

    def eval_runs_count(self):
        return self.conn.execute("select count(*) from mix.eval_runs").fetchone()[0]

    def test_filter_matters(self):
        """비교가 뜻이 있으려면 벡터가 있는 에피소드 중 거르기에 걸리는 것이 있어야 한다."""
        self.assertTrue(set(self.ids) & set(self.excluded))

    def test_same_order_as_search_py(self):
        s = self.searcher()
        for text in Q_EN:
            for top in (5, 10):
                with self.subTest(text=text, top=top):
                    tool = [r["episode_id"] for r in s.search(text, top)]
                    self.assertEqual(len(tool), top)
                    self.assertEqual(tool, self.search_py_order(text, top))
                    self.assertFalse(set(tool) & set(self.excluded))
        # 거르기를 끄면 순서가 달라지는 질문이 있어야 거르기까지 비교한 셈이다
        plain = ms.Searcher(dbname=TEST_DB, encode=self.encode)
        self.addCleanup(plain.close)
        plain._exclude = (mixdb.latest_snapshot_id(self.conn), {})
        self.assertTrue(any([r["episode_id"] for r in plain.search(t, 10)] != [r["episode_id"] for r in s.search(t, 10)]
                            for t in Q_EN))

    def test_through_mcp_same_order(self):
        server = build_server(self.searcher())
        text = Q_EN[0]
        r = call(server, {"query": text, "limit": 7})
        self.assertFalse(r.is_error, r.content)
        out = json.loads(r.content[0].text)
        self.assertEqual(out["query"], text)
        self.assertEqual([x["rank"] for x in out["results"]], list(range(1, 8)))
        self.assertEqual([x["episode_id"] for x in out["results"]], self.search_py_order(text, 7))
        sims = [x["similarity"] for x in out["results"]]
        self.assertEqual(sims, sorted(sims, reverse=True))
        for x in out["results"]:
            self.assertEqual(set(x), {"rank", "episode_id", "channel", "title", "snippet", "link", "similarity"})
            self.assertTrue(x["link"].startswith("http"), x["link"])
            self.assertNotRegex(x["snippet"], r"https?://")

    def test_tool_writes_nothing(self):
        before = self.eval_runs_count()
        s = self.searcher()
        s.search(Q_EN[1], 10)
        s.search(Q_EN[2], 3)
        self.assertEqual(self.eval_runs_count(), before)

    def test_readonly_connection_refuses_writes(self):
        conn = ms.connect_readonly(TEST_DB)
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("select current_user").fetchone()[0], mixdb.READER_ROLE)
        snap = mixdb.latest_snapshot_id(conn)
        writes = [
            ("insert into mix.eval_runs (run_id, snapshot_id, model, query_mode, question, rank, episode_id, "
             "similarity) values (gen_random_uuid(), %s, 'x', 'en', 'x', 1, 1, 0.5)", (snap,)),
            ("delete from mix.eval_runs", None),
            ("update public.episodes set title = title where episode_id = %s", (self.ids[0],)),
            ("create table mix.mcp_should_fail (x int)", None),
        ]
        for sql, params in writes:
            with self.subTest(sql=sql), self.assertRaises(psycopg.Error):
                conn.execute(sql, params)

    def test_reader_role_alone_refuses_writes(self):
        """세션 읽기 전용 설정을 빼도 계정 권한으로 막힌다."""
        conn = mixdb.connect(TEST_DB, user=mixdb.READER_ROLE)
        self.addCleanup(conn.close)
        conn.execute("set default_transaction_read_only = off")
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            conn.execute("insert into mix.eval_runs (run_id, snapshot_id, model, query_mode, question, rank, "
                         "episode_id, similarity) values (gen_random_uuid(), 1, 'x', 'en', 'x', 1, 1, 0.5)")
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            conn.execute("update public.episodes set title = title where episode_id = %s", (self.ids[0],))


if __name__ == "__main__":
    unittest.main()
