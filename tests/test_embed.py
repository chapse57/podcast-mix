"""임베딩 저장 시험. DB 시험은 시험 DB(기본 podcast_test)에서, 벡터는 가짜(길이만 맞춘 결정적 숫자)로 한다.
실제 모델은 RealModelTests 에서 모양(벡터 길이)만 확인한다.
"""

import contextlib
import hashlib
import io
import math
import os
import random
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.pgtest import (DUMP_DIR, SOURCE_DB, TEST_DB, FakeServer, check_container, counts_of,
                          docker_psql, dump_name, make_src_dump, reset_test_db, s, write_test_conf)

import embedding  # noqa: E402  (tests.pgtest 가 sys.path 에 폴더를 넣는다)
import mixdb  # noqa: E402
from embedding import MODELS  # noqa: E402

SRC_DUMP = DUMP_DIR / dump_name("test-embed-src.dump")
N = 200
SEED = 42


def fake_encoder(dim, salt=""):
    """글마다 늘 같은 단위 벡터를 내는 가짜 모델."""
    def encode(texts):
        out = []
        for t in texts:
            rnd = random.Random(hashlib.md5((salt + t).encode()).hexdigest())
            v = [rnd.uniform(-1, 1) for _ in range(dim)]
            norm = math.sqrt(sum(x * x for x in v))
            out.append([x / norm for x in v])
        return out
    return encode


class EmbedDbTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        check_container()
        make_src_dump(SRC_DUMP)
        cls.server_counts = counts_of(SOURCE_DB)

    @classmethod
    def tearDownClass(cls):
        SRC_DUMP.unlink(missing_ok=True)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.conf = self.tmp / "sync.conf"
        self.cfg = write_test_conf(self.conf)
        reset_test_db(self.cfg, SRC_DUMP)
        self.assertEqual(self.sync(dump_name("test-embed-1.dump")), 0)  # snapshot 1
        self.conn = mixdb.connect(TEST_DB)
        self.assertEqual(self.conn.info.dbname, TEST_DB)
        mixdb.ensure_schema(self.conn)
        mixdb.ensure_schema(self.conn)  # 두 번 불러도 괜찮아야 함
        self.snap = mixdb.latest_snapshot_id(self.conn)
        self.total = self.q("select count(*) from public.episodes")
        self.ids = mixdb.sample_episode_ids(self.conn, N, SEED)

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)
        for p in DUMP_DIR.glob(dump_name("test-embed-*.dump")):
            if p != SRC_DUMP:
                p.unlink()

    def sync(self, name):
        fake = FakeServer.normal(name, SRC_DUMP, self.server_counts)
        with contextlib.redirect_stdout(io.StringIO()):
            return s.main(["--config", str(self.conf)], runner=fake.runner, fetcher=fake.fetcher)

    def q(self, sql, params=()):
        return self.conn.execute(sql, params).fetchone()[0]

    def embed(self, spec, ids=None, salt=""):
        return mixdb.embed_episodes(self.conn, spec, fake_encoder(spec.dim, salt), ids or self.ids, self.snap)

    def table_digest(self, table):
        return self.q(f"select md5(coalesce(string_agg(t::text, ',' order by t::text), '')) from mix.{table} t")

    # ---------- 개수·길이 ----------

    def test_count_and_dims(self):
        self.assertEqual(len(self.ids), N)
        self.assertEqual(self.ids, mixdb.sample_episode_ids(self.conn, N, SEED))  # seed 고정이면 같은 200개
        for spec in MODELS.values():
            with self.subTest(model=spec.key):
                self.assertEqual(self.embed(spec), N)
                self.assertEqual(self.q(f"select count(*) from mix.{spec.table}"), N)
                dims = self.conn.execute(f"select distinct mix.vector_dims(embedding) from mix.{spec.table}").fetchall()
                self.assertEqual(dims, [(spec.dim,)])
                self.assertEqual(self.q(f"select count(*) from mix.{spec.table} where model <> %s", (spec.hf_name,)), 0)

    def test_wrong_dim_rejected(self):
        spec = MODELS["e5-small"]
        with self.assertRaises(ValueError):
            mixdb.embed_episodes(self.conn, spec, fake_encoder(spec.dim - 1), self.ids[:3], self.snap)
        with self.assertRaises(Exception):  # DB 도 길이가 틀린 벡터를 막는다
            mixdb.store_vectors(self.conn, spec, self.snap, [(self.ids[0], "x", [0.1] * (spec.dim - 1))])
        self.assertEqual(self.q(f"select count(*) from mix.{spec.table}"), 0)

    # ---------- 중복 ----------

    def test_reinsert_no_duplicates(self):
        spec = MODELS["qwen3-0.6b"]
        self.embed(spec)
        first = self.table_digest(spec.table)
        self.embed(spec)                       # 같은 것 다시
        self.embed(spec, ids=self.ids[:50])    # 일부 다시
        self.assertEqual(self.q(f"select count(*) from mix.{spec.table}"), N)
        self.embed(spec, salt="새 모델 버전")    # 다시 넣으면 덮어쓴다
        self.assertEqual(self.q(f"select count(*) from mix.{spec.table}"), N)
        self.assertNotEqual(self.table_digest(spec.table), first)

    # ---------- 빠진 수 ----------

    def test_count_missing(self):
        qwen, e5 = MODELS["qwen3-0.6b"], MODELS["e5-small"]
        self.assertEqual(mixdb.count_missing(self.conn, qwen), self.total)
        self.embed(qwen)
        self.assertEqual(mixdb.count_missing(self.conn, qwen), self.total - N)
        self.assertEqual(mixdb.count_missing(self.conn, e5), self.total)  # 모델끼리 섞이지 않음
        self.embed(e5, ids=self.ids[:10])
        self.assertEqual(mixdb.count_missing(self.conn, e5), self.total - 10)

    # ---------- 동기화 뒤에도 남음 ----------

    def test_survives_resync(self):
        for spec in MODELS.values():
            self.embed(spec)
        with self.conn.transaction():
            self.conn.execute("insert into mix.judgments (question_no, episode_id, score) values "
                              "(1, %s, 2), (1, %s, 0), (2, %s, 1)",
                              (self.ids[0], self.ids[1], self.ids[2]))
            self.conn.execute("insert into mix.eval_runs (run_id, snapshot_id, model, question_no, query_mode, question, "
                              "rank, episode_id, similarity) values (gen_random_uuid(), %s, %s, 1, 'ko', '불안할 때', 1, %s, 0.5)",
                              (self.snap, MODELS["e5-small"].hf_name, self.ids[0]))
        tables = [spec.table for spec in MODELS.values()] + ["judgments", "eval_runs"]
        before = {t: self.table_digest(t) for t in tables}
        self.conn.close()  # 닫아도 남아야 함(커밋 확인). 복원 중에 열린 연결도 없앤다

        self.assertEqual(self.sync(dump_name("test-embed-2.dump")), 0)

        self.conn = mixdb.connect(TEST_DB)
        self.assertEqual(self.q("select count(*) from mix.snapshots"), 2)
        self.assertEqual({t: self.table_digest(t) for t in tables}, before)
        self.assertEqual(self.q("select extnamespace::regnamespace::text from pg_extension where extname='vector'"), "mix")
        for spec in MODELS.values():
            self.assertEqual(mixdb.count_missing(self.conn, spec), self.total - N)

    # ---------- 판정 표·읽기 전용 계정 ----------

    def test_judgments_rules(self):
        import psycopg
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.conn.execute("insert into mix.judgments (question_no, episode_id, score) values (1, 1, 3)")
        self.conn.rollback()
        self.conn.execute("insert into mix.judgments (question_no, episode_id, score) values (1, 1, 1)")
        with self.assertRaises(psycopg.errors.UniqueViolation):  # 한 번 매긴 건 한 줄
            self.conn.execute("insert into mix.judgments (question_no, episode_id, score) values (1, 1, 2)")
        self.conn.rollback()

    def test_reader_select_only(self):
        self.embed(MODELS["e5-small"], ids=self.ids[:5])
        tables = docker_psql("select table_name from information_schema.tables where table_schema='mix' order by 1",
                             TEST_DB).split()
        self.assertTrue({"snapshots", "judgments", "eval_runs", "emb_qwen3_06b", "emb_e5_small"} <= set(tables))
        for t in tables:
            with self.subTest(table=t):
                n = docker_psql(f"select count(*) from mix.{t}", TEST_DB, user="podcast_reader").strip()
                self.assertTrue(n.isdigit())
        # podcast_reader 는 기본이 읽기 전용 트랜잭션이다. 그걸 풀어도 권한(SELECT만)에서 막혀야 한다
        with self.assertRaisesRegex(RuntimeError, "read-only transaction"):
            docker_psql("insert into mix.judgments (question_no, episode_id, score) values (1, 1, 1)",
                        TEST_DB, user="podcast_reader")
        with self.assertRaisesRegex(RuntimeError, "permission denied for table judgments"):
            docker_psql("start transaction read write;"
                        "insert into mix.judgments (question_no, episode_id, score) values (1, 1, 1); commit;",
                        TEST_DB, user="podcast_reader")


class DocTextTests(unittest.TestCase):

    def test_title_and_cut_at_word(self):
        desc = ("word " * 400).strip()  # 1999자
        t = embedding.doc_text("  My   Title ", desc)
        title, body = t.split("\n")
        self.assertEqual(title, "My Title")
        self.assertLessEqual(len(body), embedding.DOC_MAX_CHARS)
        self.assertTrue(body.endswith("word"))  # 단어 중간에서 안 자름

    def test_short_and_empty(self):
        self.assertEqual(embedding.doc_text("T", "a\n\n b"), "T\na b")
        self.assertEqual(embedding.doc_text("T", None), "T")


@unittest.skipIf(os.environ.get("SKIP_MODEL_TESTS"), "SKIP_MODEL_TESTS: 다른 창에서 모델이 돌고 있어 건너뜀")
class RealModelTests(unittest.TestCase):
    """.hf-cache 의 실제 모델로 벡터 길이와 접두어 처리만 확인한다."""

    def test_models(self):
        docs = ["How to brew great coffee at home: beans, grind size and water temperature",
                "The fall of the Roman Empire and the end of antiquity"]
        for spec in MODELS.values():
            with self.subTest(model=spec.key):
                model = embedding.load_model(spec)
                d = embedding.encode_docs(model, spec, docs)
                q = embedding.encode_queries(model, spec, ["집에서 커피 맛있게 내리는 법"])
                self.assertEqual(d.shape, (2, spec.dim))
                self.assertEqual(q.shape, (1, spec.dim))
                for v in list(d) + list(q):
                    self.assertAlmostEqual(float((v * v).sum()), 1.0, places=3)
                sims = d @ q[0]
                self.assertGreater(sims[0], sims[1])  # 한국어 커피 질문이 커피 글에 더 가까워야 함
                del model


if __name__ == "__main__":
    unittest.main()
