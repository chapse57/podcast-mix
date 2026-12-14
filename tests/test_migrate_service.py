"""RAG 서비스 기록 자리 이전(migrate_service) 시험. 시험 DB(PODCAST_TEST_DB)에서 한다.

- mix.service_runs 가 생기고 약속 b 의 칸을 다 가진다. 읽기 전용 계정이 읽을 수 있다
- eval_runs 가 query_mode 'service' 를 받는다. 있던 줄은 그대로. 다시 돌려도 같다
- 앱 방식 이전 전 구조에서는 멈춘다
"""

import json
import uuid

from tests.test_eval import E5, RUBRIC, DbCase

import migrate_service as ms  # noqa: E402
import mixdb  # noqa: E402
from tests.pgtest import TEST_DB  # noqa: E402

COLUMNS = {"id", "run_id", "asked_at", "question", "search_queries", "candidates", "picks", "note", "elapsed_ms",
           "model", "input_tokens", "output_tokens", "search_model", "filter_version", "snapshot_id", "error"}


class MigrateServiceTests(DbCase):

    def test_migrate(self):
        self.search(1, "ko")
        before = self.conn.execute(ms.DIGEST).fetchone()
        self.assertFalse(ms.has_service_mode(self.conn))
        self.assertTrue(ms.migrate(self.conn))
        self.assertFalse(ms.migrate(self.conn))                              # 다시 돌려도 같음
        self.assertEqual(self.conn.execute(ms.DIGEST).fetchone(), before)    # 있던 줄은 그대로
        cols = {r[0] for r in self.conn.execute("""select column_name from information_schema.columns
                                                   where table_schema = 'mix' and table_name = 'service_runs'""")}
        self.assertEqual(cols, COLUMNS)

        run_id = uuid.uuid4()
        picks = [{"episode_id": self.ids[0], "channel": "c", "title": "t", "intro_ko": "소개", "evidence": ["s."]}]
        self.conn.execute("""insert into mix.service_runs (run_id, question, search_queries, candidates, picks,
                                 elapsed_ms, model, input_tokens, output_tokens, search_model, snapshot_id)
                             values (%s, %s, %s, %s, %s, 10, 'fake', 1, 2, 'e5', %s)""",
                          (run_id, "질문", json.dumps(["q"]), self.ids[:3], json.dumps(picks),
                           mixdb.latest_snapshot_id(self.conn)))
        self.conn.execute("""insert into mix.eval_runs (run_id, snapshot_id, model, question_no, query_mode, question,
                                 rank, episode_id) values (%s, %s, %s, 1, 'service', %s, 1, %s)""",
                          (run_id, mixdb.latest_snapshot_id(self.conn), E5.name, RUBRIC.get(1).ko, self.ids[0]))
        self.conn.commit()
        with mixdb.connect(TEST_DB, user=mixdb.READER_ROLE) as reader:          # 읽기 전용 계정도 읽는다
            got = reader.execute("select picks, candidates from mix.service_runs where run_id = %s",
                                 (run_id,)).fetchone()
        self.assertEqual(got[0][0]["episode_id"], self.ids[0])
        self.assertEqual(got[1], self.ids[:3])

    def test_needs_app_mode_first(self):
        self.conn.execute("""alter table mix.eval_runs drop constraint eval_runs_query_mode_check;
                             alter table mix.eval_runs add constraint eval_runs_query_mode_check
                                 check (query_mode in ('ko', 'en'))""")
        with self.assertRaises(RuntimeError):
            ms.migrate(self.conn)
        self.assertFalse(ms.has_service_runs(self.conn))
