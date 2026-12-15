"""평가와 운영(2회차 에이전트 B) 시험: 서비스 답 채점 넣기, 근거 검사, report 서비스 칸.

진짜 서비스·LLM 을 부르지 않는다(약속 c). 가짜 ask 는 약속 a 모양으로 답하고, 진짜 ask 처럼
mix.service_runs 에 한 줄 남긴다(약속 b). service/ 폴더가 없어도 통과해야 한다.
시험 DB(PODCAST_TEST_DB)에서 한다.
"""

import contextlib
import io
import json
import re
import shutil
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

from tests.test_eval import E5, RUBRIC, DbCase, Scripted

import claude_judge as cj  # noqa: E402
import evaluation as ev  # noqa: E402
import grounding as gr  # noqa: E402
import migrate_grounding as mg  # noqa: E402
import migrate_service as ms  # noqa: E402
import mixdb  # noqa: E402
import report  # noqa: E402
import service_answers as sa  # noqa: E402
from tests.pgtest import TEST_DB  # noqa: E402


class NormTests(unittest.TestCase):

    def test_evidence_matching(self):
        note = "We talk about  dating anxiety.\nIt’s hard!  Learn the tools…"
        self.assertEqual(gr.evidence_missing(["We talk about dating anxiety.", "it's hard!",
                                              "Learn the tools…", "...learn the tools"], "Title", note), [])
        self.assertEqual(gr.evidence_missing(["Title"], "Title", ""), [])                 # 제목도 근거가 된다
        self.assertEqual(gr.evidence_missing(["They cure burnout in a week.", "  "], "T", note),
                         ["They cure burnout in a week.", "  "])                          # 없는 문장, 빈 문장

    def test_load_ask_without_service(self):
        with mock.patch.dict(sys.modules, {"service": None, "service.pipeline": None}):
            with self.assertRaises(SystemExit) as cm:
                sa.load_ask()
        self.assertIn("service/pipeline.py", str(cm.exception))


class FakeAsk:
    """약속 a 모양으로 답하는 가짜 ask. plan[질문] = (candidates, picks 에 쓸 episode_id 들, 꾸밈).
    꾸밈: 'outside' = 마지막 pick 을 후보 밖 에피소드로, 'made_up' = 첫 pick 의 근거 문장을 지어냄,
    'error' / 'empty' / 'raise' / 'bad_id' / 'no_record' = 실패 모양."""

    def __init__(self, conn, eps, plan):
        self.conn, self.eps, self.plan, self.calls = conn, eps, plan, []

    def __call__(self, question, limit=5):
        self.calls.append((question, limit))
        cands, chosen, how = self.plan[question]
        if how == "raise":
            raise RuntimeError("죽음")
        if how == "value_error":                    # A 의 추가: 빈 질문·limit 범위 밖은 ValueError (POST /ask 422)
            raise ValueError("질문이 비었음")
        run_id = str(uuid.uuid4())
        res = {"run_id": run_id, "question": question, "search_queries": ["fake query"], "candidates": cands,
               "picks": [], "note": None, "elapsed_ms": 12, "model": "fake-llm",
               "tokens": {"input": 100, "output": 20}, "error": None}
        if how == "error":
            res.update(error="llm: 시간 초과 (가짜)", candidates=[], tokens={"input": 0, "output": 0})
        elif how == "search_error":                 # A 의 추가: error 앞머리 search: (검색 실패, 예: 모델 파일)
            res.update(error="search: OSError: e5 모델 파일 없음 (가짜)", candidates=[], search_queries=["q"])
        elif how == "empty":
            res["note"] = "좋은 후보가 없습니다"
        else:
            for eid in chosen[:limit]:
                title, show, first = self.eps[eid]
                res["picks"].append({"episode_id": eid, "channel": show, "title": title,
                                     "intro_ko": f"{title} 에 대한 소개", "evidence": [first]})
            if how == "made_up":
                res["picks"][0]["evidence"] = ["This sentence is not in the shownote at all."]
        if how == "bad_id":
            res["run_id"] = "not-a-uuid"
        if how not in ("no_record", "bad_id"):
            self.conn.execute(
                """insert into mix.service_runs (run_id, question, search_queries, candidates, picks, note,
                       elapsed_ms, model, input_tokens, output_tokens, search_model, filter_version, snapshot_id, error)
                   values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'e5', 2, %s, %s)""",
                (run_id, question, json.dumps(res["search_queries"]), res["candidates"],
                 json.dumps(res["picks"], ensure_ascii=False), res["note"], res["elapsed_ms"], res["model"],
                 res["tokens"]["input"], res["tokens"]["output"], mixdb.latest_snapshot_id(self.conn), res["error"]))
        return res


class EvalOpsDbTests(DbCase):

    def setUp(self):
        super().setUp()
        self.assertTrue(ms.migrate(self.conn))
        self.assertTrue(mg.migrate(self.conn))
        self.eps = {}
        for eid, title, show, desc in self.conn.execute(
                """select e.episode_id, e.title, coalesce(s.title, ''), coalesce(e.description_text, '')
                   from public.episodes e left join public.shows s on s.trackid = e.show_trackid
                   where e.episode_id = any(%s)""", (self.ids,)):
            first = next((x for x in desc.split(". ") if len(x.split()) >= 3), title)
            self.eps[eid] = (title, show, first)
        i = self.ids
        self.plan = {RUBRIC.get(1).ko: (i[0:8], i[0:5], "made_up"),
                     RUBRIC.get(2).ko: (i[10:18], [i[10], i[11], i[30]], "outside"),   # i[30] 은 후보 밖
                     RUBRIC.get(3).ko: (i[20:28], i[20:25], "ok")}

    def run_sa(self, ask, numbers=(1, 2, 3), save=True, limit=5):
        s = Scripted([])
        return sa.run(self.conn, list(numbers), ask, limit, save=save, out=s.out, rubric=RUBRIC), s.lines

    def service_rows(self):
        return self.conn.execute(
            """select run_id, question_no, rank, episode_id, model, question, similarity, filtered, filter_version,
                      measured, snapshot_id from mix.eval_runs where query_mode = 'service'
               order by id""").fetchall()

    # ---------- ① service_answers ----------

    def test_record_service_runs(self):
        ask = FakeAsk(self.conn, self.eps, self.plan)
        stats, lines = self.run_sa(ask, save=False)
        self.assertEqual(self.service_rows(), [])                              # --dry: eval_runs 에 쓰지 않음
        self.assertEqual((stats["asked"], stats["saved"], stats["outside"]), (3, 0, 1))
        self.assertTrue(any("결과 밖" in x for x in lines))

        ask = FakeAsk(self.conn, self.eps, self.plan)
        stats, lines = self.run_sa(ask)
        self.assertEqual([q for q, _ in ask.calls], [RUBRIC.get(n).ko for n in (1, 2, 3)])  # 한국어 질문 그대로
        self.assertEqual((stats["saved"], stats["errors"], stats["outside"]), (3, 0, 1))
        rows = self.service_rows()
        self.assertEqual(len(rows), 13)
        runs = {}
        for run_id, no, rank, eid, model, q, sim, filtered, fv, measured, snap in rows:
            runs.setdefault((run_id, no), []).append((rank, eid))
            self.assertEqual((model, q, sim, filtered, fv, measured), (E5.name, RUBRIC.get(no).ko, None, True, 2, None))
            self.assertEqual(snap, mixdb.latest_snapshot_id(self.conn))
        i = self.ids
        got = {no: eids for (_, no), eids in runs.items()}
        self.assertEqual(got[1], list(enumerate(i[0:5], 1)))                    # picks 순서 = 순위
        self.assertEqual(got[2], [(1, i[10]), (2, i[11]), (3, i[30])])
        recorded = {r[0] for r in self.conn.execute("select run_id from mix.service_runs")}
        self.assertTrue({run_id for run_id, _ in runs} <= recorded)            # run_id = ask 의 run_id

        # 같은 run_id 는 다시 넣지 않는다
        run_id = next(iter(runs))[0]
        self.assertFalse(ev.record_service_run(self.conn, E5, 1, "x", run_id, [i[0]]))
        self.assertEqual(len(self.service_rows()), 13)

        # 판정 대상에 들어간다
        pending = ev.pending_judgments(self.conn, mode=ev.SERVICE)
        self.assertEqual(len(pending), 13)
        cards = cj.make_cards(self.conn, pending, RUBRIC)
        self.assertEqual({c["episode_id"] for c in cards}, {eid for _, eid in pending})

    def test_failures_not_recorded(self):
        i = self.ids
        plan = {RUBRIC.get(1).ko: ([], [], "error"), RUBRIC.get(2).ko: (i[:5], [], "empty"),
                RUBRIC.get(3).ko: (i[:5], i[:2], "raise")}
        stats, lines = self.run_sa(FakeAsk(self.conn, self.eps, plan))
        self.assertEqual((stats["errors"], stats["empty"], stats["saved"]), (2, 1, 0))
        self.assertTrue(any("llm: 시간 초과" in x for x in lines))
        self.assertTrue(any("ask 예외" in x for x in lines))
        self.assertEqual(self.service_rows(), [])

        plan = {RUBRIC.get(1).ko: (i[:5], i[:2], "bad_id"), RUBRIC.get(2).ko: (i[:5], i[:2], "no_record")}
        stats, lines = self.run_sa(FakeAsk(self.conn, self.eps, plan), numbers=(1, 2))
        self.assertEqual((stats["errors"], stats["saved"], stats["no_record"]), (1, 1, 1))
        self.assertTrue(any("service_runs 에 이 run_id 기록이 없음" in x for x in lines))
        self.assertEqual(len(self.service_rows()), 2)                          # 기록이 없어도 채점에는 넣는다

    def test_a_additions(self):
        """A 가 보고한 약속 a 추가 두 가지: 빈 질문 ValueError, error 앞머리 search:."""
        i = self.ids
        plan = {RUBRIC.get(1).ko: ([], [], "search_error"), RUBRIC.get(2).ko: ([], [], "value_error"),
                RUBRIC.get(3).ko: (i[20:28], i[20:25], "ok")}
        stats, lines = self.run_sa(FakeAsk(self.conn, self.eps, plan))
        self.assertEqual((stats["errors"], stats["saved"], stats["asked"]), (2, 1, 3))   # 나머지 질문은 돈다
        self.assertTrue(any("실패 — search: OSError" in x for x in lines))
        self.assertTrue(any("입력 오류" in x and "질문이 비었음" in x for x in lines))
        self.assertEqual({r[1] for r in self.service_rows()}, {3})

        # 근거 검사: search: 실패 실행은 채점 범위에 없고, --all 이어도 고른 것 0개로 센다
        runs = gr.scope_run_ids(self.conn)
        self.assertEqual(len(runs), 1)
        all_runs = gr.scope_run_ids(self.conn, all_runs=True)
        self.assertEqual(len(all_runs), 2)
        s = gr.summarize(self.conn, all_runs)
        self.assertEqual((s["runs"], s["picks"], s["outside"], s["no_record"]), (2, 5, 0, 0))

    def test_empty_question_not_asked(self):
        """빈 질문은 묻지 않는다(ask 가 ValueError 를 내기 전에)."""
        ask = FakeAsk(self.conn, self.eps, {})
        rubric = mock.Mock()
        rubric.get.return_value = mock.Mock(ko="  ", label="빈 질문")
        stats, lines = sa.run(self.conn, [1], ask, save=True, out=Scripted([]).out, rubric=rubric), None
        self.assertEqual(ask.calls, [])
        self.assertEqual((stats["asked"], stats["errors"], stats["saved"]), (0, 1, 0))

    def test_limit_passed(self):
        ask = FakeAsk(self.conn, self.eps, self.plan)
        self.run_sa(ask, numbers=(1,), limit=3)
        self.assertEqual(ask.calls, [(RUBRIC.get(1).ko, 3)])
        self.assertEqual(len(self.service_rows()), 3)

    def test_needs_migrate_service(self):
        self.conn.execute("""alter table mix.eval_runs drop constraint eval_runs_query_mode_check;
                             alter table mix.eval_runs add constraint eval_runs_query_mode_check
                                 check (query_mode in ('ko', 'en', 'app'))""")
        with self.assertRaises(SystemExit) as cm:
            self.run_sa(FakeAsk(self.conn, self.eps, self.plan), numbers=(3,))
        self.assertIn("migrate_service.py", str(cm.exception))

    def test_main_cli(self):
        ask = FakeAsk(self.conn, self.eps, self.plan)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(sa.main(["--db", TEST_DB, "--questions", "3", "--dry"], ask=ask), 0)
            self.assertEqual(self.service_rows(), [])
            self.assertEqual(sa.main(["--db", TEST_DB, "--questions", "3"], ask=ask), 0)
        self.assertEqual(len(self.service_rows()), 5)
        self.assertIn("미판정 5개", buf.getvalue())
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(SystemExit):
            sa.main(["--db", TEST_DB, "--limit", "11"], ask=ask)
        fail = FakeAsk(self.conn, self.eps, {RUBRIC.get(1).ko: ([], [], "error")})
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(sa.main(["--db", TEST_DB, "--questions", "1"], ask=fail), 1)   # 전부 실패면 1

    # ---------- report 서비스 칸 ----------

    def test_report_service_column(self):
        self.run_sa(FakeAsk(self.conn, self.eps, self.plan))
        self.search(1, "ko")
        ev.record_app_run(self.conn, E5, 1, RUBRIC.get(1).ko, [(1, self.ids[0])], measured=True)
        table = ev.compare_table(ev.report_rows(self.conn))
        col = (E5.name, ev.SERVICE, 2)
        self.assertEqual(sorted(table[col]), [1, 2, 3])
        self.assertEqual(table[col][2]["unjudged"], 3)
        ev.save_judgment(self.conn, 3, self.ids[20], 2)
        table = ev.compare_table(ev.report_rows(self.conn))
        self.assertEqual(table[col][3]["scores"][0], 2)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            report.print_summary(table)
            report.print_grounding(self.conn, table)
        text = buf.getvalue()
        header = text.splitlines()[1]
        self.assertTrue(header.rstrip(" |").endswith("앱 (multilingual-e5-small 거름v2) | 서비스 (multilingual-e5-small 거름v2)"),
                        header)
        self.assertIn("## 서비스 근거 검사", text)
        self.assertIn("합계: 결과 밖 1개, 지어낸 소개 0개 (판정 안 함 13개), 근거 문장이 쇼노트에 없음 1개", text)

    def test_report_without_service(self):
        self.search(1, "ko")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            report.print_grounding(self.conn, ev.compare_table(ev.report_rows(self.conn)))
        self.assertEqual(buf.getvalue(), "")                                  # 서비스 칸이 없으면 안 보임

    # ---------- ② 근거 검사 ----------

    def test_grounding(self):
        self.run_sa(FakeAsk(self.conn, self.eps, self.plan))
        runs = gr.scope_run_ids(self.conn)
        self.assertEqual(len(runs), 3)
        extra = FakeAsk(self.conn, self.eps, self.plan)(RUBRIC.get(3).ko)     # 채점에 안 넣은 실행
        self.assertEqual(len(gr.scope_run_ids(self.conn, all_runs=True)), 4)
        self.assertNotIn(uuid.UUID(extra["run_id"]), runs)

        rows = gr.pick_rows(self.conn, runs)
        self.assertEqual(len(rows), 13)
        outside = [r for r in rows if not r["inside"]]
        self.assertEqual([(r["question_no"], r["episode_id"]) for r in outside], [(2, self.ids[30])])
        bad = [r for r in rows if r["evidence_missing"]]
        self.assertEqual([(r["question_no"], r["rank"]) for r in bad], [(1, 1)])

        cards = gr.make_cards(self.conn, runs)
        self.assertEqual(len(cards), 13)
        c = cards[0]
        self.assertEqual(set(c), {"run_id", "episode_id", "question", "show", "title", "shownote", "intro_ko",
                                  "evidence", "inside_candidates"})
        self.assertNotIn("\n", c["shownote"])

        first, second = cards[0], cards[1]
        with self.assertRaises(ValueError):                                   # 그 실행의 picks 에 없는 것
            gr.save(self.conn, [{"run_id": first["run_id"], "episode_id": self.ids[49], "made_up": False,
                                 "basis": "b", "note": "n"}])
        with self.assertRaises(ValueError):                                   # 근거 문장 없음 → 하나도 저장 안 함
            gr.save(self.conn, [{"run_id": first["run_id"], "episode_id": first["episode_id"], "made_up": True,
                                 "basis": "지어낸 구절", "note": "쇼노트에 없음"},
                                {"run_id": second["run_id"], "episode_id": second["episode_id"], "made_up": False,
                                 "basis": " ", "note": "n"}])
        with self.assertRaises(ValueError):
            gr.save(self.conn, [{"run_id": first["run_id"], "episode_id": first["episode_id"], "made_up": "yes",
                                 "basis": "b", "note": "n"}])
        with self.assertRaises(ValueError) as cm:                             # 지어냄인데 basis 가 소개 안에 없음
            gr.save(self.conn, [{"run_id": first["run_id"], "episode_id": first["episode_id"], "made_up": True,
                                 "basis": "소개에 없는 말", "note": "쇼노트에 없음"}])
        self.assertIn("소개 안의 문장", str(cm.exception))
        self.assertEqual(self.q("select count(*) from mix.grounding_judgments"), 0)

        items = [{"run_id": x["run_id"], "episode_id": x["episode_id"], "made_up": k == 0,
                  "basis": x["intro_ko"] if k == 0 else "쇼노트 문장", "note": "이유"} for k, x in enumerate(cards)]
        self.assertEqual(gr.save(self.conn, items), 13)
        self.assertEqual(gr.save(self.conn, items), 0)                         # 같은 것은 그대로
        self.assertEqual(gr.make_cards(self.conn, runs), [])
        self.assertEqual(self.q("select intro_ko from mix.grounding_judgments where episode_id = %s and run_id = %s",
                                (first["episode_id"], first["run_id"])), first["intro_ko"])

        s = gr.summarize(self.conn, runs)
        self.assertEqual((s["picks"], s["outside"], s["made_up"], s["unjudged"], s["evidence_bad"], s["no_record"]),
                         (13, 1, 1, 0, 1, 0))
        self.assertTrue(gr.summary_line(s).startswith("결과 밖 1개, 지어낸 소개 1개, 근거 문장이 쇼노트에 없음 1개"))

        # 진우 판정이 있으면 그것이 먼저
        gr.save(self.conn, [dict(items[0], made_up=False, basis="쇼노트 문장", note="진우: 괜찮음")], judge=ev.JINWOO)
        self.assertEqual(gr.summarize(self.conn, runs)["made_up"], 0)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            gr.print_check(self.conn, runs)
            table = ev.compare_table(ev.report_rows(self.conn))
            report.print_grounding(self.conn, table)
        text = buf.getvalue()
        self.assertIn("**밖**", text)
        self.assertIn("합계: 결과 밖 1개, 지어낸 소개 0개, 근거 문장이 쇼노트에 없음 1개", text)

    def test_grounding_cli(self):
        self.run_sa(FakeAsk(self.conn, self.eps, self.plan), numbers=(3,))
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(gr.main(["--db", TEST_DB, "cards", str(tmp / "c.json")]), 0)
            cards = json.loads((tmp / "c.json").read_text(encoding="utf-8"))
            self.assertEqual(len(cards), 5)
            (tmp / "j.json").write_text(json.dumps(
                [{"run_id": c["run_id"], "episode_id": c["episode_id"], "made_up": False,
                  "basis": c["evidence"][0], "note": "쇼노트와 같음"} for c in cards], ensure_ascii=False),
                encoding="utf-8")
            self.assertEqual(gr.main(["--db", TEST_DB, "save", str(tmp / "j.json")]), 0)
            self.assertEqual(gr.main(["--db", TEST_DB, "check"]), 0)
        self.assertIn("근거 판정 5개 저장", buf.getvalue())
        self.assertIn("결과 밖 0개, 지어낸 소개 0개", buf.getvalue())

    def test_grounding_review(self):
        """진우 확인표: 칸 이름, claude 판정·이유는 없음, 채운 표를 읽어 claude 판정과 일치 수."""
        self.run_sa(FakeAsk(self.conn, self.eps, self.plan), numbers=(1, 3))
        runs = gr.scope_run_ids(self.conn)
        cards = gr.make_cards(self.conn, runs)
        self.assertEqual(len(cards), 10)
        secret = "CLAUDE-ONLY-이유"
        gr.save(self.conn, [{"run_id": c["run_id"], "episode_id": c["episode_id"], "made_up": k < 2,
                             "basis": c["intro_ko"] if k < 2 else c["evidence"][0], "note": f"{secret} {k}"}
                            for k, c in enumerate(cards) if k < 6])            # 7~10번은 claude 판정 없음
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        md = tmp / "grounding_review.md"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(gr.main(["--db", TEST_DB, "review", str(md)]), 0)
        self.assertIn("진우 확인표 10줄", buf.getvalue())
        text = md.read_text(encoding="utf-8")
        self.assertIn("| 번호 | 질문 | 채널 | 제목 | 한국어 소개 | 근거 쇼노트 문장 | 쇼노트 원문 | 진우 판정 |", text)
        self.assertNotIn(secret, text)                                         # claude 이유 없음
        self.assertNotIn("claude", text.lower())
        self.assertNotIn("지어냄*", text)
        keys = json.loads(gr.keys_path(md).read_text(encoding="utf-8"))
        self.assertEqual([(k["run_id"], k["episode_id"]) for k in keys],
                         [(c["run_id"], c["episode_id"]) for c in cards])
        self.assertEqual(gr.read_review(md), {n: "" for n in range(1, 11)})   # 진우 판정은 빈칸
        first_row = next(x for x in text.splitlines() if x.startswith("| 1 |"))
        self.assertIn(cards[0]["intro_ko"], first_row)
        self.assertIn(cards[0]["evidence"][0], first_row)
        self.assertIn(RUBRIC.get(1).ko, first_row)

        # 진우가 채움: 1 지어냄(일치), 2 아님(불일치), 3 지어냄(불일치), 4 아님(일치), 5 빈칸, 6 '몰라', 7 아님(claude 없음)
        marks = {1: "지어냄", 2: "아님", 3: "지어냄", 4: "**아님**", 6: "몰라", 7: "아님"}
        filled = []
        for line in text.splitlines():
            m = re.match(r"^\| (\d+) \|", line)
            if m and int(m.group(1)) in marks:
                line = line[:-len(" |  |")] + f" | {marks[int(m.group(1))]} |"
            filled.append(line)
        md.write_text("\n".join(filled) + "\n", encoding="utf-8")
        s = gr.agreement(self.conn, md)
        self.assertEqual((s["rows"], s["jinwoo"], s["both"], s["agree"], s["blank"], s["no_claude"], s["unknown"]),
                         (10, 5, 4, 2, 4, 1, [6]))
        self.assertEqual([(d[0], d[1], d[2]) for d in s["diff"]], [(2, "아님", "지어냄"), (3, "지어냄", "아님")])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(gr.main(["--db", TEST_DB, "agree", str(md)]), 0)
        self.assertIn("진우 판정 5개 중 claude 판정도 있는 것 4개: 일치 2개, 불일치 2개", buf.getvalue())
        self.assertIn(f"{secret} 1", buf.getvalue())                          # 불일치 이유는 화면에만

        # 줄을 지우거나 칸을 망가뜨리면 오류
        md.write_text("\n".join(x for x in filled if not x.startswith("| 3 |")) + "\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            gr.read_review(md)
        md.write_text("\n".join(x + " 더 |" if x.startswith("| 3 |") else x for x in filled) + "\n",
                      encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "칸 수"):
            gr.read_review(md)
        md.write_text("\n".join(x[:-2] if x.startswith("| 3 |") else x for x in filled) + "\n", encoding="utf-8")
        self.assertEqual(gr.read_review(md)[3], "지어냄")                     # 끝의 | 는 빠져도 됨

        # --run 으로 한 실행만
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(gr.main(["--db", TEST_DB, "review", str(md), "--run", str(runs[1])[:8]]), 0)
        self.assertIn("진우 확인표 5줄", buf.getvalue())

    def test_grounding_latest_same_bundle(self):
        """--latest: 질문마다 최근 실행. review 표·cards·agree 가 같은 함수로 같은 묶음을 본다."""
        self.run_sa(FakeAsk(self.conn, self.eps, self.plan))
        old = gr.scope_run_ids(self.conn)
        self.run_sa(FakeAsk(self.conn, self.eps, self.plan))                  # 다시 돌림 → 새 실행 3개
        FakeAsk(self.conn, self.eps, self.plan)(RUBRIC.get(1).ko)             # 채점에 안 넣은 실행(최근이어도 제외)
        scored = gr.scope_run_ids(self.conn)
        self.assertEqual(len(scored), 6)
        latest = gr.latest_run_ids(self.conn)
        self.assertEqual(latest, [x for x in scored if x not in old])          # 두 번째 묶음, 질문 번호 순
        self.assertEqual([self.q("select min(question_no) from mix.eval_runs where run_id = %s", (x,))
                          for x in latest], [1, 2, 3])
        self.assertEqual(gr.select_runs(self.conn, latest=True), latest)
        self.assertEqual(gr.select_runs(self.conn, latest=True, runs=[str(old[0])[:8]]), [old[0]])  # --run 이 먼저
        self.assertEqual(gr.select_runs(self.conn), scored)

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        md, cj_path = tmp / "grounding_review.md", tmp / "cards.json"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(gr.main(["--db", TEST_DB, "review", str(md), "--latest"]), 0)
            self.assertEqual(gr.main(["--db", TEST_DB, "cards", str(cj_path), "--latest"]), 0)
        want = gr.bundle_keys(self.conn, latest)
        self.assertEqual(len(want), 13)                                        # 5 + 3 + 5, 소개 전부
        review_keys = [(k["run_id"], k["episode_id"])
                       for k in json.loads(gr.keys_path(md).read_text(encoding="utf-8"))]
        cards = json.loads(cj_path.read_text(encoding="utf-8"))
        self.assertEqual(review_keys, want)
        self.assertEqual([(c["run_id"], c["episode_id"]) for c in cards], want)   # 같은 묶음, 같은 순서
        self.assertTrue({k[0] for k in want} <= {str(x) for x in latest})

        # claude 가 그 카드 전부 판정 → agree --latest 는 묶음이 같아 통과, 진우 빈칸이면 비교 0
        gr.save(self.conn, [{"run_id": c["run_id"], "episode_id": c["episode_id"], "made_up": False,
                             "basis": c["evidence"][0], "note": "쇼노트와 같음"} for c in cards])
        self.assertEqual(gr.make_cards(self.conn, latest), [])                # 판정한 것은 cards 에서 빠짐
        self.assertEqual(gr.bundle_keys(self.conn, latest), want)              # 묶음 자체는 그대로
        s = gr.agreement(self.conn, md, latest)
        self.assertEqual((s["rows"], s["blank"]), (13, 13))

        # 다른 묶음으로 만든 표는 agree --latest 가 멈춘다
        md_all = tmp / "all.md"
        with contextlib.redirect_stdout(io.StringIO()):
            gr.main(["--db", TEST_DB, "review", str(md_all)])
        self.assertEqual(len(json.loads(gr.keys_path(md_all).read_text(encoding="utf-8"))), 26)
        with self.assertRaisesRegex(ValueError, "묶음"):
            gr.agreement(self.conn, md_all, latest)
        with self.assertRaisesRegex(ValueError, "묶음"):
            gr.main(["--db", TEST_DB, "agree", str(md_all), "--latest"])
        gr.agreement(self.conn, md_all)                                        # 옵션 없으면 묶음 검사 안 함
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            gr.main(["--db", TEST_DB, "review", str(md), "--latest", "--all"])   # 함께 못 씀

    def test_rubric_has_made_up_rule(self):
        rubric = (Path(__file__).resolve().parent.parent / "RUBRIC.md").read_text(encoding="utf-8")
        for phrase in ("쇼노트에 근거가 없는 것은 \"지어냄\"", "번역이 쇼노트의 뜻을 바꾼 것도 \"지어냄\"",
                       "\"~할 때 들어 볼 만하다\")는 세지 않음"):
            self.assertIn(phrase, rubric)
            self.assertIn(phrase, gr.__doc__)
        self.assertFalse(any("지어낸" in q.ko for q in ev.load_rubric().questions))  # 새 절이 질문으로 읽히지 않음

    def test_grounding_without_table(self):
        self.run_sa(FakeAsk(self.conn, self.eps, self.plan), numbers=(1,))
        self.conn.execute("drop table mix.grounding_judgments")
        runs = gr.scope_run_ids(self.conn)
        s = gr.summarize(self.conn, runs)
        self.assertFalse(s["table"])
        self.assertEqual((s["picks"], s["outside"]), (5, 0))
        self.assertIn("판정 표 없음", gr.summary_line(s))
        self.assertEqual(len(gr.make_cards(self.conn, runs)), 5)              # 카드는 표 없이도 뽑는다
        with self.assertRaises(SystemExit):
            gr.save(self.conn, [])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            report.print_grounding(self.conn, ev.compare_table(ev.report_rows(self.conn)))
        self.assertIn("migrate_grounding.py", buf.getvalue())

    def test_no_record_run_counted(self):
        plan = {RUBRIC.get(1).ko: (self.ids[:5], self.ids[:2], "no_record")}
        self.run_sa(FakeAsk(self.conn, self.eps, plan), numbers=(1,))
        run_id = self.conn.execute("select run_id from mix.eval_runs where query_mode = 'service'").fetchone()[0]
        s = gr.summarize(self.conn, [run_id])
        self.assertEqual((s["picks"], s["no_record"]), (0, 1))
        self.assertIn("service_runs 기록 없는 실행 1개", gr.summary_line(s))

    # ---------- migrate_grounding ----------

    def test_migrate_grounding(self):
        self.assertFalse(mg.migrate(self.conn))                                # 다시 돌려도 같음
        run_id = uuid.uuid4()
        self.conn.execute("""insert into mix.grounding_judgments (run_id, episode_id, made_up, basis, note, intro_ko)
                             values (%s, 1, false, 'b', 'n', '소개')""", (run_id,))
        with self.assertRaises(Exception):                                     # 빈 근거 문장은 표가 막는다
            self.conn.execute("""insert into mix.grounding_judgments (run_id, episode_id, made_up, basis, note,
                                     intro_ko) values (%s, 2, false, '', 'n', '소개')""", (run_id,))
        with mixdb.connect(TEST_DB, user=mixdb.READER_ROLE) as reader:          # 읽기 전용 계정도 읽는다
            self.assertEqual(reader.execute("select judge from mix.grounding_judgments").fetchone()[0], "claude")


if __name__ == "__main__":
    unittest.main()
