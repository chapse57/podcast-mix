"""검색·판정·보고와 embed_all 시험. podcast_test 에서 가짜 벡터로 한다."""

import shutil
import tempfile
import unittest
from pathlib import Path

from tests.pgtest import DUMP_DIR, SOURCE_DB, check_container, counts_of, fresh_mix_db, make_src_dump
from tests.test_embed import fake_encoder

import embed_all  # noqa: E402
import evaluation as ev  # noqa: E402
import mixdb  # noqa: E402
from embedding import MODELS  # noqa: E402

SRC_DUMP = DUMP_DIR / "test-eval-src.dump"
E5 = MODELS["e5-small"]
Q1, Q2 = "나 연애 조언 상담이 필요해", "출퇴근길에 가볍게 웃을 수 있는 거 틀어줘"


class Scripted:
    """judge_loop 에 정해 둔 답을 차례로 주고, 무엇을 물었는지 기록한다."""

    def __init__(self, answers):
        self.answers, self.asked, self.lines = list(answers), 0, []

    def ask(self, prompt):
        self.asked += 1
        if not self.answers:
            raise EOFError
        return self.answers.pop(0)

    def out(self, line=""):
        self.lines.append(line)


class VerdictTests(unittest.TestCase):

    def test_rules(self):
        self.assertEqual(ev.verdict([2, 1, 1, 1, 1]), ev.PASS)
        self.assertEqual(ev.verdict([2, 2, 2, 2, 0]), ev.FAIL)       # 0점 하나면 불합격
        self.assertEqual(ev.verdict([1, 1, 1, 1, 1]), ev.FAIL)       # 2점이 없으면 불합격
        self.assertEqual(ev.verdict([2, None, 1, 1, 1]), ev.PENDING)  # 미판정은 0으로 치지 않음
        self.assertEqual(ev.verdict([None] * 5), ev.PENDING)
        self.assertEqual(ev.verdict([0, None, None, None, None]), ev.FAIL)  # 0점이 있으면 이미 확정
        self.assertEqual(ev.verdict([1, None, 1, 1, 1]), ev.PENDING)  # 남은 게 2점일 수 있음


class RubricTests(unittest.TestCase):

    def test_parse_real_rubric(self):
        r = ev.load_rubric()
        self.assertEqual([(n, q) for n, q, _ in r.questions], [
            (1, "나 연애 조언 상담이 필요해"),
            (2, "출퇴근길에 가볍게 웃을 수 있는 거 틀어줘"),
            (3, "요즘 의욕이 없는데 동기부여 되는 얘기 듣고 싶어")])
        c = r.criteria("출퇴근길에 가볍게 웃을 수 있는 거 틀어줘")
        self.assertIn("영어나 한국어가 아니면 0", c)
        self.assertIn("- 2: 웃기거나 유쾌한 분위기가 중심", c)
        self.assertNotIn("연애와 무관", c)                         # 다른 질문 기준은 안 섞임
        self.assertIsNone(r.criteria("없는 질문"))
        self.assertEqual(r.question(3), "요즘 의욕이 없는데 동기부여 되는 얘기 듣고 싶어")


class EvalDbTests(unittest.TestCase):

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
        self.conn = fresh_mix_db(self.tmp / "sync.conf", SRC_DUMP, self.server_counts, "test-eval-1.dump")
        self.ids = mixdb.sample_episode_ids(self.conn, 50, 7)
        mixdb.embed_episodes(self.conn, E5, fake_encoder(E5.dim), self.ids, mixdb.latest_snapshot_id(self.conn))
        self.encode = fake_encoder(E5.dim, salt="질문")

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)
        for p in DUMP_DIR.glob("test-eval-*.dump"):
            if p != SRC_DUMP:
                p.unlink()

    def search(self, q, top=5):
        return ev.search_with_vector(self.conn, E5, self.encode([q])[0], q, top=top)

    def q(self, sql, params=()):
        return self.conn.execute(sql, params).fetchone()[0]

    # ---------- 검색 기록 ----------

    def test_search_records_run(self):
        run_id, rows = self.search(Q1)
        self.assertEqual([r[0] for r in rows], [1, 2, 3, 4, 5])
        sims = [r[4] for r in rows]
        self.assertEqual(sims, sorted(sims, reverse=True))
        self.assertTrue(all(r[1] in self.ids for r in rows))      # 벡터 있는 것만 나옴
        self.assertTrue(all(r[2] and r[3] for r in rows))         # 채널명·제목
        saved = self.conn.execute("select rank, episode_id, model, query_mode, question from mix.eval_runs "
                                  "where run_id = %s order by rank", (run_id,)).fetchall()
        self.assertEqual(saved, [(r[0], r[1], E5.hf_name, "ko", Q1) for r in rows])

    # ---------- 판정 재사용 ----------

    def test_judgment_reuse(self):
        self.search(Q1)
        self.search(Q1)  # 같은 질문 두 번 → 같은 5개
        self.assertEqual(len(ev.pending_judgments(self.conn)), 5)  # 겹치면 한 번만

        a = Scripted(["2", "q"])                                   # 하나 매기고 그만
        self.assertEqual(ev.judge_loop(self.conn, a.ask, a.out), 1)
        self.assertEqual(self.q("select count(*) from mix.judgments"), 1)  # 그만둬도 남음
        self.assertEqual(len(ev.pending_judgments(self.conn)), 4)

        b = Scripted(["x", "1", "s", "0", "1"])                    # 잘못된 입력은 다시 묻고, s 는 건너뜀
        self.assertEqual(ev.judge_loop(self.conn, b.ask, b.out), 3)
        self.assertEqual(len(ev.pending_judgments(self.conn)), 1)  # 건너뛴 1개만 남음

        c = Scripted(["2"])
        ev.judge_loop(self.conn, c.ask, c.out)
        self.assertEqual(c.asked, 1)                                # 이미 판정한 건 다시 안 물음
        d = Scripted([])
        self.assertEqual(ev.judge_loop(self.conn, d.ask, d.out), 0)
        self.assertEqual(d.asked, 0)

        self.search(Q1)                                             # 다시 검색해도 안 물음
        self.assertEqual(ev.pending_judgments(self.conn), [])
        self.search(Q2)                                             # 다른 질문이면 같은 에피소드도 새로 물음
        self.assertEqual(len(ev.pending_judgments(self.conn)), 5)

    def test_eof_saves_what_was_judged(self):
        self.search(Q1)
        a = Scripted(["1", "2"])  # 세 번째에서 EOF(Ctrl+Z 등)
        self.assertEqual(ev.judge_loop(self.conn, a.ask, a.out), 2)
        self.assertEqual(self.q("select count(*) from mix.judgments"), 2)

    # ---------- 보고 ----------

    def test_report_counts_unjudged_separately(self):
        run1, rows = self.search(Q1)
        ev.judge_loop(self.conn, *self._answers(["2", "1", "1"]))      # 5개 중 3개만
        rep = {r["run_id"]: r for r in ev.report_rows(self.conn)}
        self.assertEqual(rep[run1]["scores"], [2, 1, 1, None, None])
        self.assertEqual(rep[run1]["unjudged"], 2)
        self.assertEqual(rep[run1]["verdict"], ev.PENDING)              # 미판정을 0점으로 치지 않음

        ev.judge_loop(self.conn, *self._answers(["1", "2"]))           # run1 나머지 → 0점 없고 2점 있음
        run2, _ = self.search(Q2, top=10)                               # 보고는 상위 5개만
        ev.judge_loop(self.conn, *self._answers(["1", "0"]))           # 판정은 먼저 나온 순서 → run2 1·2위

        rep = {r["run_id"]: r for r in ev.report_rows(self.conn)}
        self.assertEqual((rep[run1]["scores"], rep[run1]["unjudged"], rep[run1]["verdict"]),
                         ([2, 1, 1, 1, 2], 0, ev.PASS))
        self.assertEqual((rep[run2]["scores"], rep[run2]["unjudged"], rep[run2]["verdict"]),
                         ([1, 0, None, None, None], 3, ev.FAIL))

    @staticmethod
    def _answers(answers):
        s = Scripted(answers + ["q"])
        return s.ask, s.out

    # ---------- 기준 보여 주기 ----------

    def test_judge_shows_rubric_and_skips_questions_without_one(self):
        self.search(Q1)
        self.search("기준이 아직 없는 새 질문")
        a = Scripted(["1", "q"])
        ev.judge_loop(self.conn, a.ask, a.out)
        text = "\n".join(a.lines)
        self.assertIn("연애·관계 고민을 다루고 조언이 있음", text)        # ① 기준
        self.assertIn("쇼노트가 링크뿐이거나 비어 있어서", text)          # 공통 기준
        self.assertIn("기준 없음 — RUBRIC.md 에 먼저 적을 것, 건너뜀: 기준이 아직 없는 새 질문", text)
        self.assertEqual(self.q("select count(*) from mix.judgments where question <> %s", (Q1,)), 0)

    # ---------- 다시 매기기 ----------

    def judge_all(self, question, scores):
        self.search(question)
        a = Scripted(scores + ["q"])
        ev.judge_loop(self.conn, a.ask, a.out)
        return self.conn.execute("select episode_id, score from mix.judgments where question = %s "
                                 "order by judged_at, episode_id", (question,)).fetchall()

    def test_redo_history_and_enter_keeps(self):
        before = self.judge_all(Q1, ["2", "1", "1", "2", "1"])
        self.judge_all(Q2, ["1", "1", "1", "1", "1"])
        # Enter, 0 으로 바꿈, 같은 점수(2) 다시, 잘못된 입력 뒤 Enter, 그리고 그만
        a = Scripted(["", "0", "1", "x", "", "q"])
        self.assertEqual(ev.redo_loop(self.conn, 1, a.ask, a.out), 1)
        self.assertIn("지금 점수: 2", "\n".join(a.lines))
        self.assertIn("연애·관계 고민을 다루고 조언이 있음", "\n".join(a.lines))

        after = dict(self.conn.execute("select episode_id, score from mix.judgments where question = %s",
                                       (Q1,)).fetchall())
        expect = dict(before)
        expect[before[1][0]] = 0
        self.assertEqual(after, expect)                         # Enter·같은 점수는 그대로
        hist = self.conn.execute("select question, episode_id, old_score, new_score from mix.judgment_history"
                                 ).fetchall()
        self.assertEqual(hist, [(Q1, before[1][0], 1, 0)])       # 바뀐 것만 기록

        ev.change_judgment(self.conn, Q1, before[1][0], 2)       # 덮어써도 이전 기록은 남음
        hist = self.conn.execute("select old_score, new_score from mix.judgment_history order by id").fetchall()
        self.assertEqual(hist, [(1, 0), (0, 2)])
        q2 = self.conn.execute("select count(*) from mix.judgments where question = %s and score <> 1",
                               (Q2,)).fetchone()[0]
        self.assertEqual(q2, 0)                                  # 다른 질문은 안 건드림

    def test_report_uses_new_score(self):
        self.judge_all(Q1, ["2", "1", "1", "1", "1"])
        run_id = self.conn.execute("select run_id from mix.eval_runs limit 1").fetchone()[0]
        rep = {r["run_id"]: r for r in ev.report_rows(self.conn)}
        self.assertEqual(rep[run_id]["verdict"], ev.PASS)

        ev.redo_loop(self.conn, 1, *self._answers(["", "", "", "", "0"]))  # 5위를 0점으로
        rep = {r["run_id"]: r for r in ev.report_rows(self.conn)}
        self.assertEqual(rep[run_id]["scores"][:4], [2, 1, 1, 1])
        self.assertIn(0, rep[run_id]["scores"])
        self.assertEqual(rep[run_id]["verdict"], ev.FAIL)

    def test_redo_unknown_number(self):
        with self.assertRaises(SystemExit):
            ev.redo_loop(self.conn, 9, *self._answers([]))

    # ---------- embed_all: 끊겨도 이어짐 ----------

    def test_embed_all_resumes(self):
        total = self.q("select count(*) from public.episodes")
        base = fake_encoder(E5.dim)
        calls = {"n": 0}

        def flaky(texts):
            calls["n"] += 1
            if calls["n"] == 3:
                raise KeyboardInterrupt  # 세 번째 묶음에서 끊김
            return base(texts)

        with self.assertRaises(KeyboardInterrupt):
            embed_all.embed_all(self.conn, E5, flaky, chunk=100, log=lambda *_: None)
        self.assertEqual(mixdb.count_missing(self.conn, E5), total - 50 - 200)  # 앞 두 묶음은 저장됨

        logs = []
        done = embed_all.embed_all(self.conn, E5, base, chunk=1000, log=logs.append)
        self.assertEqual(done, total - 250)
        self.assertEqual(mixdb.count_missing(self.conn, E5), 0)
        self.assertEqual(self.q(f"select count(*) from mix.{E5.table}"), total)  # 중복 없음
        self.assertIn(f"할 것 {total - 250}", logs[0])


if __name__ == "__main__":
    unittest.main()
