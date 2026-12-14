"""앱(Claude 데스크톱 + MCP) 답을 채점에 넣기 시험.

- 제목·채널 맞추기: 대소문자·문장부호 차이, 줄인 제목, 같은 제목 여럿(채널·calls.log 로 고름), 못 찾음
- calls.log: 그 시각 창 안의 결과에 있었는지, 없으면 '결과 밖'
- 기록: 방식 app, e5, 거르기 v2, 앱 순서(못 찾은 자리는 비움), similarity 빈칸, 한국어 질문. 두 번 넣어도 한 번
- 이전(migrate_app_mode): 옛 구조에서는 기록을 막고, 이전하면 받는다. 다시 돌려도 같다
- report 요약에 '앱' 칸(e5 칸 옆), judge --app 은 측정용 앱 답 상위 5 중 미판정만
- 측정용(--measured): 같은 질문의 이전 앱 답은 측정용 아님 표시(지우지 않음), 이전은 있던 앱 답을 측정용 아님으로
- episode_id 로 바로 준 답, claude 가 먼저 매기고 진우 확인으로 넘긴 것만 judge --ask
시험 DB(PODCAST_TEST_DB)에서 한다.
"""

import contextlib
import io
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tests.test_eval import E5, RUBRIC, DbCase, Scripted

import app_answers as aa  # noqa: E402
import evaluation as ev  # noqa: E402
import migrate_app_mode as mam  # noqa: E402
import mixdb  # noqa: E402
import report  # noqa: E402

KST = timezone(timedelta(hours=9))


def catalog(rows):
    """DB 없이 Catalog 를 만든다. rows: (episode_id, 제목, 채널)."""
    c = aa.Catalog.__new__(aa.Catalog)
    c.rows = [(eid, aa.norm(t), aa.norm(s), t, s) for eid, t, s in rows]
    return c


class MatchTests(unittest.TestCase):

    def test_norm(self):
        self.assertEqual(aa.norm("Ep. 12: Love — It’s Complicated!"), "ep 12 love its complicated")
        self.assertEqual(aa.norm("ＡＢＣ  Show"), "abc show")

    def test_match(self):
        c = catalog([(1, "How to Fix a Fight", "Love Talk"),
                     (2, "Best Of: Funny Stories", "Comedy Hour"),
                     (3, "Best Of: Funny Stories", "Other Show"),
                     (4, "Episode 200: Getting Your Motivation Back After Burnout", "Drive")])
        self.assertEqual(c.match("how to fix a fight", None)[0], 1)
        self.assertEqual(c.match("How to Fix a Fight", "Love Talk Podcast")[0], 1)       # 채널을 조금 다르게 써도
        eid, how = c.match("How to Fix a Fight", "Wrong Channel")                       # 제목이 하나뿐이면 받되 표시
        self.assertEqual(eid, 1)
        self.assertIn("채널 다름", how)
        self.assertEqual(c.match("Best Of: Funny Stories", "Comedy Hour")[0], 2)          # 같은 제목은 채널로
        self.assertIsNone(c.match("Best Of: Funny Stories", None)[0])                    # 못 고르면 못 찾음
        self.assertEqual(c.match("Best Of: Funny Stories", None, prefer={3})[0], 3)       # calls.log 로 고름
        self.assertEqual(c.match("Getting Your Motivation Back After Burnout", "Drive")[0], 4)  # 줄인 제목
        self.assertIsNone(c.match("Love", None)[0])                                     # 짧은 글은 부분 일치 안 함
        self.assertIsNone(c.match("Nothing Like This", None)[0])

    def test_log_window(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        log = tmp / "calls.log"
        lines = [{"time": "2026-12-14T12:00:00+09:00", "query": "a", "limit": 5,
                  "results": [{"rank": 1, "episode_id": 10}, {"rank": 2, "episode_id": 11}]},
                 {"time": "2026-12-14T12:50:00+09:00", "query": "b", "limit": 5,
                  "results": [{"rank": 1, "episode_id": 12}]},
                 {"time": "2026-12-14T12:51:00+09:00", "query": "c", "limit": 5, "error": "x"}]
        log.write_text("\n".join(json.dumps(x) for x in lines) + "\n깨진 줄\n", encoding="utf-8")
        entries = aa.read_log(log)
        self.assertEqual(len(entries), 2)                       # 실패한 줄·깨진 줄은 뺀다
        when = datetime(2026, 12, 14, 12, 52, tzinfo=KST)
        window = aa.log_window(entries, when)
        self.assertEqual([e[1] for e in window], ["b"])         # 30분 창
        self.assertEqual(aa.seen_in(entries, 11)[0][1:], ("a", 2))
        self.assertEqual(aa.seen_in(window, 11), [])
        self.assertEqual(aa.read_log(tmp / "없음.log"), [])


class AppDbTests(DbCase):

    def setUp(self):
        super().setUp()
        rows = self.conn.execute(
            """select e.episode_id, e.title, coalesce(s.title, '') from public.episodes e
               left join public.shows s on s.trackid = e.show_trackid
               where e.episode_id = any(%s) order by e.episode_id""", (self.ids[:4],)).fetchall()
        self.eps = rows
        self.when = datetime(2026, 12, 14, 12, 21, tzinfo=KST)
        # calls.log: 앞 둘만 검색 결과에 있었다
        self.log = [(self.when - timedelta(minutes=2), "I need relationship advice",
                     {rows[0][0]: 1, rows[1][0]: 2})]

    def answer(self):
        """1번 질문 앱 답: 찾음(결과 안), 못 찾음, 찾음(결과 안), 찾음(결과 밖)."""
        e = self.eps
        return {"question_no": 1, "time": self.when,
                "picks": [(e[0][1].upper(), e[0][2]), ("No Such Episode Title At All", "Nobody"),
                          (e[1][1], None), (e[2][1], e[2][2])]}

    def run_app(self, answers, save=True, measured=True):
        s = Scripted([])
        stats = aa.run(self.conn, answers, self.log, save=save, out=s.out, rubric=RUBRIC, measured=measured)
        return stats, s.lines

    def test_save_and_report(self):
        stats, lines = self.run_app([self.answer()], save=False)
        self.assertEqual((stats["unmatched"], stats["outside"], stats["saved"]), (1, 1, 0))
        self.assertTrue(any("결과 밖" in x for x in lines))
        self.assertEqual(self.q("select count(*) from mix.eval_runs"), 0)     # 저장 안 하면 쓰지 않음

        stats, _ = self.run_app([self.answer()])
        self.assertEqual(stats["saved"], 1)
        got = self.conn.execute(
            """select rank, episode_id, query_mode, model, question_no, question, similarity, filtered,
                      filter_version, ran_at from mix.eval_runs order by rank""").fetchall()
        e = self.eps
        self.assertEqual([(r[0], r[1]) for r in got], [(1, e[0][0]), (3, e[1][0]), (4, e[2][0])])  # 앱 순서, 2는 빔
        for r in got:
            self.assertEqual(r[2:9], (ev.APP, E5.hf_name, 1, RUBRIC.get(1).ko, None, True, 2))
            self.assertEqual(r[9], self.when)
        self.assertEqual(self.q("select bool_and(measured) from mix.eval_runs"), True)

        stats, _ = self.run_app([self.answer()])                              # 다시 넣어도 한 번
        self.assertEqual((stats["saved"], stats["skipped"]), (0, 1))
        self.assertEqual(self.q("select count(distinct run_id) from mix.eval_runs"), 1)

        # report: 앱 칸은 같은 모델(e5) 칸들 바로 뒤
        self.search(1, "ko")
        table = ev.compare_table(ev.report_rows(self.conn))
        col = (E5.hf_name, ev.APP, 2)
        self.assertEqual(table[col][1]["unjudged"], 3)
        self.assertTrue(report.col_name(col).startswith("앱"))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            report.print_summary(table)
        header = buf.getvalue().splitlines()[1]
        self.assertTrue(header.rstrip(" |").endswith("앱 (multilingual-e5-small 거름v2)"), header)

    def test_judge_app_only_unjudged(self):
        self.run_app([self.answer()])
        ko_run, _ = self.search(1, "ko")
        app_ids = [self.eps[i][0] for i in (0, 1, 2)]
        ev.save_judgment(self.conn, 1, app_ids[0], 2)                      # 이미 판정한 것은 다시 묻지 않음
        pending = ev.pending_judgments(self.conn, mode=ev.APP)
        self.assertEqual(pending, [(1, app_ids[1]), (1, app_ids[2])])
        s = Scripted(["1", "0", "q"])
        self.assertEqual(ev.judge_loop(self.conn, s.ask, s.out, RUBRIC, mode=ev.APP), 2)
        self.assertEqual(ev.pending_judgments(self.conn, mode=ev.APP), [])
        self.assertTrue(any("앱 답" in x for x in s.lines))
        self.assertTrue(ev.pending_judgments(self.conn))                    # ko 실행 것은 남아 있음

    def test_migrate(self):
        self.conn.execute("""alter table mix.eval_runs drop constraint eval_runs_query_mode_check;
                             alter table mix.eval_runs add constraint eval_runs_query_mode_check
                                 check (query_mode in ('ko', 'en'));
                             alter table mix.eval_runs alter column similarity set not null""")
        self.search(1, "ko")
        before = self.conn.execute(mam.DIGEST).fetchone()
        self.assertFalse(mixdb.has_app_mode(self.conn))
        with self.assertRaises(SystemExit):                                  # 이전 전에는 기록을 막음
            ev.record_app_run(self.conn, E5, 1, RUBRIC.get(1).ko, [(1, self.ids[0])])
        self.assertTrue(mam.migrate(self.conn))
        self.assertFalse(mam.migrate(self.conn))                             # 다시 돌려도 같음
        self.assertTrue(mixdb.has_app_mode(self.conn))
        self.assertEqual(self.conn.execute(mam.DIGEST).fetchone(), before)   # 있던 줄은 그대로
        ev.record_app_run(self.conn, E5, 1, RUBRIC.get(1).ko, [(1, self.ids[0])])

    def test_measured_marks_earlier_and_scopes(self):
        e = [r[0] for r in self.eps]
        old = {"question_no": 1, "time": self.when - timedelta(hours=2), "picks": [(None, None, e[3])]}
        other = {"question_no": 2, "time": self.when - timedelta(hours=2), "picks": [(None, None, e[3])]}
        self.run_app([old, other], measured=False)                          # 측정용 아님으로 넣은 것
        self.assertEqual(ev.pending_judgments(self.conn, mode=ev.APP), [])  # 측정용 아니면 채점 안 함
        self.assertEqual(ev.pending_judgments(self.conn), [])
        self.assertNotIn((E5.hf_name, ev.APP, 2), ev.compare_table(ev.report_rows(self.conn)))

        six = {"question_no": 1, "time": self.when, "picks": [(None, None, x) for x in self.ids[:6]]}
        stats, lines = self.run_app([six])
        self.assertEqual(stats["saved"], 1)
        self.assertTrue(any("episode_id 직접" in x for x in lines))
        self.assertEqual(self.q("select count(*) from mix.eval_runs"), 8)  # 지우지 않음
        got = self.conn.execute("""select question_no, measured, count(*) from mix.eval_runs
                                   group by 1, 2 order by 1, 2""").fetchall()
        self.assertEqual(got, [(1, False, 1), (1, True, 6), (2, False, 1)])  # 같은 질문의 이전 것만 표시
        self.assertEqual(ev.pending_judgments(self.conn, mode=ev.APP), [(1, x) for x in self.ids[:5]])  # 6위 뺌
        table = ev.compare_table(ev.report_rows(self.conn))
        self.assertEqual(len(table[(E5.hf_name, ev.APP, 2)][1]["scores"]), 5)

        bad = {"question_no": 1, "time": self.when, "picks": [(None, None, 1)]}  # 없는 id
        stats, lines = self.run_app([bad], save=False)
        self.assertEqual(stats["unmatched"], 1)
        self.assertTrue(any("episode_id 가 없음" in x for x in lines))

    def test_claude_first_then_ask_jinwoo(self):
        import claude_judge as cj
        picks = {"question_no": 2, "time": self.when, "picks": [(None, None, x) for x in self.ids[:3]]}
        self.run_app([picks])
        cards = cj.make_cards(self.conn, ev.pending_judgments(self.conn, mode=ev.APP), RUBRIC)
        self.assertEqual([c["episode_id"] for c in cards], self.ids[:3])
        cj.save_claude(self.conn, [
            {"question_no": 2, "episode_id": self.ids[0], "score": 2, "note": "웃김"},
            {"question_no": 2, "episode_id": self.ids[1], "score": 1, "note": "애매", "ask_jinwoo": True},
            {"question_no": 2, "episode_id": self.ids[2], "score": 0, "note": "무거움"}])
        self.assertEqual(ev.pending_judgments(self.conn, mode=ev.APP), [])
        t = ev.ask_targets(self.conn)
        self.assertEqual([(x["episode_id"], x["claude"], x["note"]) for x in t], [(self.ids[1], 1, "애매")])
        s = Scripted(["0"])
        self.assertEqual(ev.ask_loop(self.conn, s.ask, s.out, RUBRIC), 1)
        self.assertTrue(any("claude 이유: 애매" in x for x in s.lines))
        self.assertEqual(self.q("select score from mix.judgments where judge = 'jinwoo' and episode_id = %s",
                                (self.ids[1],)), 0)
        self.assertEqual(ev.ask_targets(self.conn), [])
        x = ev.compare_table(ev.report_rows(self.conn))[(E5.hf_name, ev.APP, 2)][2]
        self.assertEqual((x["scores"], x["judges"]), ([2, 0, 0], [ev.CLAUDE, ev.JINWOO, ev.CLAUDE]))

    def test_migrate_marks_existing_app_rows(self):
        ev.record_app_run(self.conn, E5, 1, RUBRIC.get(1).ko, [(1, self.ids[0])], measured=True)
        self.search(1, "ko")
        self.conn.execute("alter table mix.eval_runs drop column measured")  # 칸이 생기기 전 DB
        self.assertFalse(mixdb.has_app_mode(self.conn))
        self.assertEqual(ev.pending_judgments(self.conn, mode=ev.APP), [])     # 칸이 없어도 깨지지 않음
        self.assertTrue(ev.report_rows(self.conn))
        before = self.conn.execute(mam.DIGEST).fetchone()
        self.assertTrue(mam.migrate(self.conn))
        self.assertEqual(self.conn.execute(mam.DIGEST).fetchone(), before)
        got = self.conn.execute("select query_mode, measured from mix.eval_runs group by 1, 2 order by 1").fetchall()
        self.assertEqual(got, [("app", False), ("ko", None)])                 # 있던 앱 답은 측정용 아님

    def test_load_answers(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        p = tmp / "a.json"
        p.write_text(json.dumps([{"question_no": 2, "time": "2026-12-14T12:17:00+09:00",
                                  "picks": [{"title": "T", "channel": "C"}, {"title": "U"}]},
                                 {"question_no": 3, "picks": [{"episode_id": 7}]}], ensure_ascii=False),
                     encoding="utf-8")
        a = aa.load_answers(p)
        self.assertEqual(a[0]["picks"], [("T", "C", None), ("U", None, None)])
        self.assertEqual(a[0]["time"], datetime(2026, 12, 14, 12, 17, tzinfo=KST))
        self.assertIsNone(a[1]["time"])
        self.assertEqual(a[1]["picks"], [(None, None, 7)])


if __name__ == "__main__":
    unittest.main()
