"""검색·판정·보고, 질문 번호로 옮기기, embed_all 시험. podcast_test 에서 가짜 벡터로 한다."""

import shutil
import tempfile
import unittest
from pathlib import Path

from tests.pgtest import (DUMP_DIR, SOURCE_DB, check_container, counts_of, dump_name, fresh_mix_db,
                          make_src_dump)
from tests.test_embed import fake_encoder

import embed_all  # noqa: E402
import evaluation as ev  # noqa: E402
import migrate_question_no as mig  # noqa: E402
import mixdb  # noqa: E402
import textfilter  # noqa: E402
from embedding import MODELS  # noqa: E402

SRC_DUMP = DUMP_DIR / dump_name("test-eval-src.dump")
E5 = MODELS["e5-small"]
RUBRIC = ev.load_rubric()
Q1, Q2, Q3 = (RUBRIC.get(n).ko for n in (1, 2, 3))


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


def answers(xs):
    s = Scripted(list(xs) + ["q"])
    return s.ask, s.out


class VerdictTests(unittest.TestCase):

    def test_rules(self):
        self.assertEqual(ev.verdict([2, 1, 1, 1, 1]), ev.PASS)
        self.assertEqual(ev.verdict([2, 2, 2, 2, 0]), ev.FAIL)       # 0점 하나면 불합격
        self.assertEqual(ev.verdict([1, 1, 1, 1, 1]), ev.FAIL)       # 2점이 없으면 불합격
        self.assertEqual(ev.verdict([2, None, 1, 1, 1]), ev.PENDING)  # 미판정은 0으로 치지 않음
        self.assertEqual(ev.verdict([None] * 5), ev.PENDING)
        self.assertEqual(ev.verdict([0, None, None, None, None]), ev.FAIL)  # 0점이 있으면 이미 확정
        self.assertEqual(ev.verdict([1, None, 1, 1, 1]), ev.PENDING)  # 남은 게 2점일 수 있음


class TextFilterTests(unittest.TestCase):
    """실제 데이터에서 본 모양들로 거르기 규칙을 확인한다."""

    # 실제 쇼노트 그대로
    SELF_OBSESSED_MOTIVATION = (
        "📱 join our community to chat with likeminded women: https://discord.gg/qbXANwERvQWatch the full video of "
        "this episode on my YouTube: https://www.youtube.com/channel/UCBnHZUkOqg73h7gWiIu0ITAMy Instagram: "
        "https://www.instagram.com/tamkaur/?hl=en ALL MY LINKS: https://stan.store/tamkaur")
    TIME_MANAGEMENT = "Get instant access to the Why You Aren’t Taking Action Video :\xa0 successbykayla.com"
    DATING_ANXIETY = (
        "Dating can feel overwhelming and challenging for many people. Navigating dating anxiety and fears can be "
        "easier when you have the right tools and awareness. Listen to today's show to learn the tools to date better "
        "while managing your anxiety and fears.\xa0 In this episode with Alistair Wolfe we discuss relationship "
        "advice\xa0topics that include: Recognizing our innate desire for connection while not losing yourself while "
        "dating Early steps for dating success and important questions to ask yourself Setting realistic expectations "
        "for what dating and relationships should look like What to do if you feel there is a lack of effort when "
        "you're dating The importance of being honest with yourself during the different stages of dating And much "
        "more! Sponsored ﻿BetterHelp\xa0is an online therapy platform that will assess your needs and match you "
        "with your own licensed professional therapist. Start living a happier life today and get 10% off\xa0your first "
        "month by visiting\xa0BetterHelp.com/IDO. Go to FieldsOfGreen.com and use promo code \"IDO\" to get\xa015% off "
        "your first order and FREE rush shipping. If you love this episode (and our podcast!), would you mind giving "
        "us a\xa0review in iTunes? Learn more about your ad choices. Visit megaphone.fm/adchoices")

    def test_promo_only_shownotes_are_filtered(self):
        self.assertEqual(textfilter.clean_content(self.SELF_OBSESSED_MOTIVATION), "")
        self.assertEqual(textfilter.filter_reason("listen to this for motivation.", self.SELF_OBSESSED_MOTIVATION),
                         "short")
        self.assertEqual(textfilter.filter_reason("#673 Celebrating Yourself Ahead Of Time : Life Coaching / Mindset",
                                                  self.TIME_MANAGEMENT), "short")
        self.assertEqual(textfilter.filter_reason("Anabel Alonso - Sin fundamento", ""), "short")
        self.assertEqual(textfilter.filter_reason("Title", None), "short")

    def test_real_content_is_kept(self):
        self.assertIsNone(textfilter.filter_reason("Dealing With Dating Anxiety", self.DATING_ANXIETY))
        content = textfilter.clean_content(self.DATING_ANXIETY)
        self.assertIn("Navigating dating anxiety and fears", content)
        for promo in ("BetterHelp", "promo code", "iTunes", "ad choices", "http", "megaphone"):
            self.assertNotIn(promo, content)                                    # 홍보 문장은 통째로 빠짐

    def test_channel_boilerplate(self):
        repeated = "Thanks for spending your morning with the whole crew here at the studio, see you next week!"
        notes = [f"Short note {i}. {repeated}" for i in range(9)] + ["A different episode entirely about gardening."]
        boiler = textfilter.channel_boilerplate(notes)
        self.assertIn(textfilter.sentence_key(repeated), boiler)
        self.assertEqual(textfilter.filter_reason("Ep 1", notes[0]), None)            # 채널을 모르면 통과
        self.assertEqual(textfilter.filter_reason("Ep 1", notes[0], boiler), "short")  # 되풀이 문구를 빼면 짧음
        self.assertEqual(len(textfilter.channel_boilerplate(notes[:2])), 0)           # 두 번은 되풀이로 안 봄
        # Time Management 채널: 200개 모두 같은 한 줄 → 되풀이이자 링크 문장
        tm = textfilter.channel_boilerplate([self.TIME_MANAGEMENT] * 200)
        self.assertEqual(textfilter.filter_reason("#734 How To Build Your Belief", self.TIME_MANAGEMENT, tm), "short")

    def test_spanish_is_not_english(self):
        self.assertEqual(textfilter.filter_reason(
            "David Navarro - Noches CC Vigo",
            "Con la presencia de David Navarro, que interpretó en un gran teatro un texto con lo mejor de sus años "
            "en Comedy Central. Ya saben: Energía, indignación e inteligencia a partes iguales."), "not_en")
        self.assertEqual(textfilter.filter_reason("제목", "한국어나 다른 문자로만 된 쇼노트는 라틴 문자가 아니라서 영어가 아님으로 "
                                                         "친다. 지금 데이터에는 없다. " * 2), "not_en")

    def test_terse_english_passes(self):
        # 흔한 영어 단어가 적은 기사체도 영어로 본다
        self.assertIsNone(textfilter.filter_reason(
            "Jim Acosta & John Bresnahan",
            "The Jim Acosta Show’s Jim Acosta examines Trump’s Nobel Prize claims. Punchbowl News’ John Bresnahan "
            "details the chaos in Speaker Mike Johnson’s Congress. See omnystudio.com/listener for privacy information."))

    def test_promo_words_only_in_promo_form(self):
        # 본문에 나오는 join/YouTube/links 는 홍보가 아니다
        self.assertIsNone(textfilter.filter_reason("Relationship Hacks",
            "Join me this week as I give you several relationship hacks that you can begin using to eliminate drama "
            "in your relationship. This week come discover how simple that process can be."))
        self.assertIsNone(textfilter.filter_reason("Ep. 284: Feel-Good Productivity (w/ Ali Abdaal)",
            "Cal talks with Ali Abdaal about his journey from doctor to YouTube sensation, and then dives deep into "
            "his new book about productivity that feels good."))
        desc = ("Joe sits down with Dustin Poirier, a mixed martial artist, entrepreneur, and philanthropist, to talk "
                "about his last fight.www.ufc.com/athlete/dustin-poirier Perplexity: Download the app at "
                "https://pplx.ai/rogan. Buy 1 Get 1 Free Trucker Hat with code ROGAN at https://ha.com")
        content = textfilter.clean_content(desc)
        self.assertIn("Joe sits down with Dustin Poirier", content)    # 문장 끝에 붙은 링크는 떼어 냄
        self.assertNotIn("ROGAN", content)
        self.assertIsNone(textfilter.filter_reason("JRE MMA Show #176 with Dustin Poirier", desc))
        # 홍보가 붙은 문장은 통째로 빠진다
        glued = ("Sometimes you just be slumping tbh and that's okay. How to move through a not so motivated period "
                 "and get inspired again Follow us on Instagram @girlswithgoals")
        self.assertEqual(textfilter.clean_content(glued), "Sometimes you just be slumping tbh and that's okay.")


class RubricTests(unittest.TestCase):

    def test_parse_real_rubric(self):
        self.assertEqual([(q.no, q.ko, q.en) for q in RUBRIC.questions], [
            (1, "나 연애 조언 상담이 필요해", "I need relationship advice"),
            (2, "출퇴근길에 가볍게 웃을 수 있는 거 틀어줘", "something light and funny to listen to on my commute"),
            (3, "요즘 의욕이 없는데 동기부여 되는 얘기 듣고 싶어",
             "I've been feeling unmotivated lately and want to hear something motivating")])
        c = RUBRIC.criteria(2)
        self.assertIn("영어나 한국어가 아니면 0", c)
        self.assertIn("- 2: 웃기거나 유쾌한 분위기가 중심", c)
        self.assertNotIn("연애와 무관", c)          # 다른 질문 기준은 안 섞임
        self.assertNotIn("영어 질문:", c)           # 영어 문장은 기준 글이 아님
        self.assertIn("내용이 얕은 것과 없는 것은 다르다", c)  # 12/13 22:04 진우가 정한 공통 기준
        self.assertIsNone(RUBRIC.criteria(9))
        self.assertEqual(RUBRIC.get(3).text("en"),
                         "I've been feeling unmotivated lately and want to hear something motivating")
        self.assertEqual(RUBRIC.number_of("I need relationship advice"), 1)
        self.assertEqual(RUBRIC.number_of(Q2), 2)
        self.assertIsNone(RUBRIC.number_of("아무 문장"))
        with self.assertRaises(SystemExit):
            RUBRIC.get(9)


class DbCase(unittest.TestCase):
    """podcast_test + 가짜 동기화 + e5 가짜 벡터 50개."""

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
        self.conn = fresh_mix_db(self.tmp / "sync.conf", SRC_DUMP, self.server_counts, dump_name("test-eval-1.dump"))
        self.ids = mixdb.sample_episode_ids(self.conn, 50, 7)
        mixdb.embed_episodes(self.conn, E5, fake_encoder(E5.dim), self.ids, mixdb.latest_snapshot_id(self.conn))
        self.encode = fake_encoder(E5.dim, salt="질문")

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)
        for p in DUMP_DIR.glob(dump_name("test-eval-*.dump")):
            if p != SRC_DUMP:
                p.unlink()

    def search(self, no, lang="ko", top=5, vec_text=None):
        """RUBRIC.md no 번 질문을 lang 문장으로 검색. vec_text 를 주면 그 글의 벡터를 쓴다(결과를 겹치게 할 때)."""
        text = RUBRIC.get(no).text(lang)
        return ev.search_with_vector(self.conn, E5, self.encode([vec_text or text])[0], text, top, lang, no)

    def episodes(self, run_id):
        return [r[0] for r in self.conn.execute("select episode_id from mix.eval_runs where run_id = %s "
                                                "order by rank", (run_id,))]

    def q(self, sql, params=()):
        return self.conn.execute(sql, params).fetchone()[0]


class EvalDbTests(DbCase):

    # ---------- 검색 기록 ----------

    def test_search_records_run(self):
        run_id, rows = self.search(2, "en")
        self.assertEqual([r[0] for r in rows], [1, 2, 3, 4, 5])
        sims = [r[4] for r in rows]
        self.assertEqual(sims, sorted(sims, reverse=True))
        self.assertTrue(all(r[1] in self.ids for r in rows))      # 벡터 있는 것만 나옴
        self.assertTrue(all(r[2] and r[3] for r in rows))         # 채널명·제목
        saved = self.conn.execute("select rank, episode_id, model, question_no, query_mode, question "
                                  "from mix.eval_runs where run_id = %s order by rank", (run_id,)).fetchall()
        self.assertEqual(saved, [(r[0], r[1], E5.hf_name, 2, "en", RUBRIC.get(2).en) for r in rows])

    # ---------- 판정 재사용 ----------

    def test_judgment_reuse(self):
        self.search(1)
        self.search(1)  # 같은 질문 두 번 → 같은 5개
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

        self.search(1)                                              # 다시 검색해도 안 물음
        self.assertEqual(ev.pending_judgments(self.conn), [])
        self.search(2, vec_text=Q1)                                 # 번호가 다르면 같은 에피소드도 새로 물음
        self.assertEqual(len(ev.pending_judgments(self.conn)), 5)

    def test_ko_and_en_share_judgments(self):
        ko_run, _ = self.search(1, "ko")
        en_run, _ = self.search(1, "en", vec_text=Q1)               # 영어 문장, 같은 결과
        self.assertEqual(self.episodes(ko_run), self.episodes(en_run))
        self.assertEqual(len(ev.pending_judgments(self.conn)), 5)  # 10개가 아니라 5개
        ev.judge_loop(self.conn, *answers(["2", "1", "1", "0", "1"]))
        self.assertEqual(ev.pending_judgments(self.conn), [])

        rep = {r["run_id"]: r for r in ev.report_rows(self.conn)}
        self.assertEqual(rep[ko_run]["scores"], [2, 1, 1, 0, 1])
        self.assertEqual(rep[en_run]["scores"], [2, 1, 1, 0, 1])    # 영어 실행도 같은 판정
        self.assertEqual((rep[en_run]["mode"], rep[en_run]["question_no"]), ("en", 1))

        en2_run, _ = self.search(1, "en", top=10)                  # 다른 결과: 처음 보는 것만 묻는다
        new = set(self.episodes(en2_run)) - set(self.episodes(ko_run))
        self.assertEqual({e for _, e in ev.pending_judgments(self.conn)}, new)

    def test_free_question_not_judged(self):
        ev.search_with_vector(self.conn, E5, self.encode(["자유"])[0], "아무 문장", 5, "ko", None)
        self.assertEqual(ev.pending_judgments(self.conn), [])
        a = Scripted([])
        self.assertEqual(ev.judge_loop(self.conn, a.ask, a.out), 0)
        self.assertIn("기준 없는 자유 질문 검색 1개는 판정하지 않음", "\n".join(a.lines))

    def test_eof_saves_what_was_judged(self):
        self.search(1)
        a = Scripted(["1", "2"])  # 세 번째에서 EOF(Ctrl+Z 등)
        self.assertEqual(ev.judge_loop(self.conn, a.ask, a.out), 2)
        self.assertEqual(self.q("select count(*) from mix.judgments"), 2)

    # ---------- 기준 보여 주기 ----------

    def test_judge_shows_rubric_and_skips_numbers_without_one(self):
        self.search(1)
        ev.search_with_vector(self.conn, E5, self.encode(["9번"])[0], "기준이 아직 없는 9번", 5, "ko", 9)
        a = Scripted(["1", "q"])
        ev.judge_loop(self.conn, a.ask, a.out)
        text = "\n".join(a.lines)
        self.assertIn("① 나 연애 조언 상담이 필요해 / I need relationship advice", text)
        self.assertIn("연애·관계 고민을 다루고 조언이 있음", text)        # ① 기준
        self.assertIn("쇼노트가 링크·홍보뿐이거나 비어 있어서 에피소드 내용을 확인할 수 없으면, 제목이 맞아 보여도 0 "
                      "(내용을 모르는 걸 추천하면 안 되므로)", text)  # 공통 기준
        self.assertIn("기준 없음 — RUBRIC.md 에 9번이 없어 건너뜀", text)
        self.assertEqual(self.q("select count(*) from mix.judgments where question_no <> 1"), 0)

    # ---------- 다시 매기기 ----------

    def judge_all(self, no, scores):
        self.search(no)
        ev.judge_loop(self.conn, *answers(scores))
        return self.conn.execute("select episode_id, score from mix.judgments where question_no = %s "
                                 "order by judged_at, episode_id", (no,)).fetchall()

    def test_redo_history_and_enter_keeps(self):
        before = self.judge_all(1, ["2", "1", "1", "2", "1"])
        self.judge_all(2, ["1", "1", "1", "1", "1"])
        # Enter, 0 으로 바꿈, 같은 점수(1) 다시, 잘못된 입력 뒤 Enter, 그리고 그만
        a = Scripted(["", "0", "1", "x", "", "q"])
        self.assertEqual(ev.redo_loop(self.conn, 1, a.ask, a.out), 1)
        self.assertIn("지금 점수: 2", "\n".join(a.lines))
        self.assertIn("연애·관계 고민을 다루고 조언이 있음", "\n".join(a.lines))

        after = dict(self.conn.execute("select episode_id, score from mix.judgments where question_no = 1"))
        expect = dict(before)
        expect[before[1][0]] = 0
        self.assertEqual(after, expect)                         # Enter·같은 점수는 그대로
        hist = self.conn.execute("select question_no, episode_id, old_score, new_score from mix.judgment_history"
                                 ).fetchall()
        self.assertEqual(hist, [(1, before[1][0], 1, 0)])        # 바뀐 것만 기록

        ev.change_judgment(self.conn, 1, before[1][0], 2)        # 덮어써도 이전 기록은 남음
        hist = self.conn.execute("select old_score, new_score from mix.judgment_history order by id").fetchall()
        self.assertEqual(hist, [(1, 0), (0, 2)])
        self.assertEqual(self.q("select count(*) from mix.judgments where question_no = 2 and score <> 1"), 0)

    def test_report_uses_new_score(self):
        self.judge_all(1, ["2", "1", "1", "1", "1"])
        run_id = self.q("select run_id from mix.eval_runs limit 1")
        rep = {r["run_id"]: r for r in ev.report_rows(self.conn)}
        self.assertEqual(rep[run_id]["verdict"], ev.PASS)

        ev.redo_loop(self.conn, 1, *answers(["", "", "", "", "0"]))  # 마지막을 0점으로
        rep = {r["run_id"]: r for r in ev.report_rows(self.conn)}
        self.assertEqual(sorted(rep[run_id]["scores"]), [0, 1, 1, 1, 2])
        self.assertEqual(rep[run_id]["verdict"], ev.FAIL)

    def test_redo_unknown_number(self):
        with self.assertRaises(SystemExit):
            ev.redo_loop(self.conn, 9, *answers([]))

    # ---------- 보고 ----------

    def test_report_counts_unjudged_separately(self):
        run1, _ = self.search(1)
        ev.judge_loop(self.conn, *answers(["2", "1", "1"]))         # 5개 중 3개만
        rep = {r["run_id"]: r for r in ev.report_rows(self.conn)}
        self.assertEqual(rep[run1]["scores"], [2, 1, 1, None, None])
        self.assertEqual(rep[run1]["unjudged"], 2)
        self.assertEqual(rep[run1]["verdict"], ev.PENDING)          # 미판정을 0점으로 치지 않음

        ev.judge_loop(self.conn, *answers(["1", "2"]))
        run2, _ = self.search(2, top=10)                             # 보고는 상위 5개만
        ev.judge_loop(self.conn, *answers(["1", "0"]))              # 판정은 먼저 나온 순서 → run2 1·2위
        rep = {r["run_id"]: r for r in ev.report_rows(self.conn)}
        self.assertEqual((rep[run1]["scores"], rep[run1]["unjudged"], rep[run1]["verdict"]),
                         ([2, 1, 1, 1, 2], 0, ev.PASS))
        self.assertEqual((rep[run2]["scores"], rep[run2]["unjudged"], rep[run2]["verdict"]),
                         ([1, 0, None, None, None], 3, ev.FAIL))

    def test_compare_table(self):
        old_ko1, _ = self.search(1, "ko", vec_text="옛 실행")      # 나중 실행에 덮여야 함
        ko1, _ = self.search(1, "ko")
        ko2, _ = self.search(2, "ko")
        en1, _ = self.search(1, "en", vec_text=Q1)                  # ko1 과 같은 결과 → 판정 공유
        ev.search_with_vector(self.conn, E5, self.encode(["자유"])[0], "아무 문장", 5, "ko", None)  # 표에서 빠짐
        # ko1/en1: 2 2 1 1 1 → 합격, 0점 0, 2점 2 / ko2: 2 0 ... → 불합격 / 옛 실행은 아무거나
        for rank, eid in enumerate(self.episodes(ko1), 1):
            ev.save_judgment(self.conn, 1, eid, 2 if rank <= 2 else 1)
        for rank, eid in enumerate(self.episodes(ko2), 1):
            if rank <= 3:
                ev.save_judgment(self.conn, 2, eid, {1: 2, 2: 0, 3: 2}[rank])  # 4·5위는 미판정
        for eid in self.episodes(old_ko1):
            ev.save_judgment(self.conn, 1, eid, 0)

        t = ev.compare_table(ev.report_rows(self.conn))
        self.assertEqual(set(t), {(E5.hf_name, "ko", None), (E5.hf_name, "en", None)})  # 실행한 조합만
        ko, en = t[(E5.hf_name, "ko", None)], t[(E5.hf_name, "en", None)]
        self.assertEqual(set(ko), {1, 2})                              # 자유 질문은 없음
        self.assertEqual(ko[1]["run_id"], ko1)                         # 최근 실행
        self.assertEqual((ko[1]["scores"], ko[1]["verdict"], ko[1]["zeros"], ko[1]["twos"]),
                         ([2, 2, 1, 1, 1], ev.PASS, 0, 2))
        self.assertEqual((en[1]["scores"], en[1]["verdict"]), ([2, 2, 1, 1, 1], ev.PASS))
        self.assertEqual((ko[2]["scores"], ko[2]["verdict"], ko[2]["zeros"], ko[2]["twos"], ko[2]["unjudged"]),
                         ([2, 0, 2, None, None], ev.FAIL, 1, 2, 2))
        self.assertNotIn(2, en)

    # ---------- 검색 거르기 ----------

    def test_filtered_search_excludes_and_records(self):
        plain, _ = self.search(1)
        top = self.episodes(plain)
        exclude = {top[0]: "short", top[2]: "not_en"}
        run_id, rows = ev.search_with_vector(self.conn, E5, self.encode([Q1])[0], Q1, 5, "ko", 1, exclude)
        got = [r[1] for r in rows]
        self.assertTrue(set(got).isdisjoint(exclude))
        self.assertEqual(got[:3], [top[1], top[3], top[4]])                 # 나머지 순서는 그대로
        self.assertEqual({r[0] for r in self.conn.execute(
            "select distinct filtered from mix.eval_runs where run_id = %s", (run_id,))}, {True})
        self.assertEqual({r[0] for r in self.conn.execute(
            "select distinct filtered from mix.eval_runs where run_id = %s", (plain,))}, {False})
        same, _ = ev.search_with_vector(self.conn, E5, self.encode([Q1])[0], Q1, 5, "ko", 1, {})  # 빈 거르기
        self.assertEqual(self.episodes(same), top)
        self.assertTrue(self.q("select bool_and(filtered) from mix.eval_runs where run_id = %s", (same,)))

        t = ev.compare_table(ev.report_rows(self.conn))
        v = textfilter.VERSION
        self.assertEqual(set(t), {(E5.hf_name, "ko", None), (E5.hf_name, "ko", v)})  # 거르기 판은 따로 칸
        self.assertEqual(t[(E5.hf_name, "ko", v)][1]["run_id"], same)
        self.assertEqual(self.q("select distinct filter_version from mix.eval_runs where run_id = %s", (run_id,)), v)
        self.assertIsNone(self.q("select distinct filter_version from mix.eval_runs where run_id = %s", (plain,)))

    def fsearch(self, no, lang="ko", exclude=(), version=None, vec_text=None):
        """거르기 검색. version 을 주면 그 판으로 고쳐 적는다(옛 판 실행 흉내)."""
        text = RUBRIC.get(no).text(lang)
        run_id, _ = ev.search_with_vector(self.conn, E5, self.encode([vec_text or RUBRIC.get(no).ko])[0], text, 5,
                                          lang, no, dict.fromkeys(exclude, "short"))
        if version is not None:
            self.conn.execute("update mix.eval_runs set filter_version = %s where run_id = %s", (version, run_id))
        return run_id

    def test_latest_filtered_scope(self):
        free, _ = ev.search_with_vector(self.conn, E5, self.encode([Q1])[0], "번호 없는 자유 질문", 10, "ko", None)
        ten = self.episodes(free)                                     # 순위만 보려고(자유 질문은 채점 안 함)
        self.search(1)                                                # 거르기 없는 실행: 1~5위
        v1 = self.fsearch(1, exclude=ten[:5], version=1)              # 옛 판: 6~10위
        old_v2 = self.fsearch(1, exclude=ten[:2])                     # 지금 판, 예전 실행: 3~7위
        new_v2 = self.fsearch(1)                                      # 지금 판, 최근 실행: 1~5위
        q2_en = self.fsearch(2, "en", vec_text="둘째 질문")
        self.assertEqual(self.episodes(v1), ten[5:])
        self.assertEqual(self.episodes(new_v2), ten[:5])

        latest = set(ev.latest_filtered_runs(self.conn, E5.hf_name))
        self.assertEqual(latest, {new_v2, q2_en})                     # 질문×방식마다 최근 것 하나
        scoped = ev.pending_judgments(self.conn, E5.hf_name)
        self.assertEqual({(n, e) for n, e in scoped},
                         {(1, e) for e in self.episodes(new_v2)} | {(2, e) for e in self.episodes(q2_en)})
        everything = {e for n, e in ev.pending_judgments(self.conn) if n == 1}
        self.assertTrue(set(ten[7:]).isdisjoint(everything))          # 옛 판에만 나온 8~10위는 안 물음
        self.assertTrue(set(ten[:7]) <= everything)                   # 거르기 없는 실행·지금 판 실행은 물음
        self.assertEqual(self.q("select count(distinct run_id) from mix.eval_runs where filter_version = 1"), 1)  # 기록은 남음

        a = Scripted(["q"])
        ev.judge_loop(self.conn, a.ask, a.out, latest_model=E5.hf_name)
        n1 = len(self.episodes(new_v2))
        n2 = len({e for e in self.episodes(q2_en)})
        self.assertIn(f"판정할 것 (multilingual-e5-small 최근 거르기 실행) {n1 + n2}개: ① {n1}개, ② {n2}개",
                      "\n".join(a.lines))                              # 질문별 개수를 먼저 보여 줌
        ev.judge_loop(self.conn, *answers(["1"] * (n1 + n2)), latest_model=E5.hf_name)
        self.assertEqual(ev.pending_judgments(self.conn, E5.hf_name), [])
        self.assertTrue(ev.pending_judgments(self.conn))               # 범위 밖(6·7위 등)은 남아 있음

    def test_dropped_by_filter(self):
        plain, _ = self.search(1)
        top = self.episodes(plain)
        self.fsearch(1, exclude=[top[1]], version=1)                  # 옛 판은 비교에 안 씀
        self.fsearch(1, exclude=[top[0], top[2]])                     # 지금 판: 1·3위가 빠짐
        self.fsearch(2)                                               # ② 는 거르기 없는 실행이 없어 비교 안 함
        ev.save_judgment(self.conn, 1, top[0], 0)
        rows = ev.dropped_by_filter(self.conn, E5.hf_name)
        self.assertEqual([(r["question_no"], r["mode"], r["rank"], r["episode_id"], r["score"]) for r in rows],
                         [(1, "ko", 1, top[0], 0), (1, "ko", 3, top[2], None)])
        self.assertTrue(all(r["show"] and r["title"] for r in rows))

    def test_backfill_filter_version(self):
        import migrate_filter_version as mfv
        runs = [self.fsearch(1), self.fsearch(2), self.fsearch(3)]
        plain, _ = self.search(1)
        self.conn.execute("update mix.eval_runs set filter_version = null where filtered")
        for run, t in zip(runs, ["2026-12-13 20:57+09", "2026-12-13 21:01+09", "2026-12-13 21:16+09"]):
            self.conn.execute("update mix.eval_runs set ran_at = %s where run_id = %s", (t, run))
        self.assertEqual(mfv.backfill(self.conn), {1: 2, 2: 1})
        got = dict(self.conn.execute("select run_id, max(filter_version) from mix.eval_runs group by run_id"))
        self.assertEqual([got[r] for r in runs + [plain]], [1, 1, 2, None])
        self.assertEqual(mfv.backfill(self.conn), {1: 2, 2: 1})        # 두 번 돌려도 같음

    def test_filtered_column_added_to_old_eval_runs(self):
        self.search(1)
        self.conn.execute("alter table mix.eval_runs drop column filtered")
        mixdb.ensure_schema(self.conn)                                       # 없던 칸이 생기고
        self.assertEqual(self.q("select count(*) from mix.eval_runs where filtered = false"), 5)  # 옛 줄은 false

    def test_excluded_episodes_on_db(self):
        eid = self.ids[0]
        # description_text 는 description 에서 만들어지는 칸이라 description 을 바꾼다
        self.conn.execute("update public.episodes set description = %s where episode_id = %s",
                          ("Listen at https://example.com/x Follow us on Instagram: @show", eid))
        ex = textfilter.excluded_episodes(self.conn)
        self.assertEqual(ex.get(eid), "short")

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


# 옮기기 전(문장 단위) 표 구조. 실제 podcast DB 에 있던 그대로
OLD_DDL = """
drop table mix.judgments, mix.judgment_history, mix.eval_runs;
create table mix.judgments (
    question text not null, episode_id bigint not null,
    score smallint not null check (score in (0, 1, 2)),
    judged_at timestamptz not null default now(),
    primary key (question, episode_id));
create table mix.judgment_history (
    id bigserial primary key, question text not null, episode_id bigint not null,
    old_score smallint not null check (old_score in (0, 1, 2)),
    new_score smallint not null check (new_score in (0, 1, 2)),
    changed_at timestamptz not null default now());
create table mix.eval_runs (
    id bigserial primary key, run_id uuid not null, ran_at timestamptz not null default now(),
    snapshot_id bigint not null references mix.snapshots(id), model text not null,
    query_mode text not null check (query_mode in ('ko', 'en')), question text not null,
    rank int not null check (rank >= 1), episode_id bigint not null, similarity real not null,
    unique (run_id, rank));
"""


class MigrationTests(DbCase):
    """podcast DB 와 같은 모양(질문 3개 × 5개 판정 15개, 기록 2개)을 옛 구조로 만들고 옮긴다."""

    SCORES = {Q1: [2, 0, 2, 2, 2], Q2: [0, 0, 1, 1, 0], Q3: [0, 0, 0, 0, 0]}

    def setUp(self):
        super().setUp()
        self.conn.execute(OLD_DDL)
        snap = mixdb.latest_snapshot_id(self.conn)
        for k, (q, scores) in enumerate(self.SCORES.items()):
            eids = self.ids[k * 5:(k + 1) * 5]
            for rank, (eid, s) in enumerate(zip(eids, scores), 1):
                self.conn.execute("insert into mix.eval_runs (run_id, snapshot_id, model, query_mode, question, rank, "
                                  "episode_id, similarity) values (%s, %s, %s, 'ko', %s, %s, %s, 0.8)",
                                  (f"00000000-0000-0000-0000-00000000000{k}", snap, E5.hf_name, q, rank, eid))
                self.conn.execute("insert into mix.judgments (question, episode_id, score) values (%s, %s, %s)",
                                  (q, eid, s))
        self.conn.execute("insert into mix.judgment_history (question, episode_id, old_score, new_score) values "
                          "(%s, %s, 1, 0), (%s, %s, 2, 0)", (Q1, self.ids[1], Q2, self.ids[5]))
        self.old_report = sorted((r[3], r[4]) for r in self.conn.execute(mig.OLD_REPORT_SQL))

    def test_migrate_keeps_scores_and_report(self):
        self.assertTrue(mixdb.is_old_judgment_schema(self.conn))
        with self.assertRaisesRegex(RuntimeError, "옛 구조"):
            mixdb.ensure_schema(self.conn)                         # 옛 구조에서는 다른 도구가 멈춘다

        s = mig.migrate(self.conn, RUBRIC, log=lambda *_: None)
        self.assertEqual((s["judgments"], s["history"], s["runs"]), (15, 2, 3))
        self.assertFalse(mixdb.is_old_judgment_schema(self.conn))

        after = {(n, e): sc for n, e, sc in self.conn.execute("select question_no, episode_id, score from mix.judgments")}
        expect = {}
        for k, (q, scores) in enumerate(self.SCORES.items()):
            for eid, sc in zip(self.ids[k * 5:(k + 1) * 5], scores):
                expect[(k + 1, eid)] = sc
        self.assertEqual(after, expect)                                  # 점수 15개 그대로
        self.assertEqual(self.conn.execute("select question_no, episode_id, old_score, new_score "
                                           "from mix.judgment_history order by id").fetchall(),
                         [(1, self.ids[1], 1, 0), (2, self.ids[5], 2, 0)])
        new_report = sorted((r["question"], r["scores"]) for r in ev.report_rows(self.conn))
        self.assertEqual(new_report, self.old_report)                     # 보고 그대로
        self.assertEqual([r["verdict"] for r in sorted(ev.report_rows(self.conn), key=lambda r: r["question_no"])],
                         [ev.FAIL, ev.FAIL, ev.FAIL])

        mixdb.ensure_schema(self.conn)                                   # 옮긴 뒤엔 정상
        self.assertIsNone(mig.migrate(self.conn, RUBRIC, log=lambda *_: None))  # 두 번째는 할 일 없음
        ev.save_judgment(self.conn, 1, self.ids[40], 2)                  # 새 구조로 쓰기
        self.assertEqual(self.q("select count(*) from mix.judgments"), 16)

    def test_unknown_question_rolls_back(self):
        snap = mixdb.latest_snapshot_id(self.conn)
        self.conn.execute("insert into mix.eval_runs (run_id, snapshot_id, model, query_mode, question, rank, "
                          "episode_id, similarity) values (gen_random_uuid(), %s, %s, 'ko', 'RUBRIC 에 없는 문장', 1, %s, 0.5)",
                          (snap, E5.hf_name, self.ids[0]))
        with self.assertRaisesRegex(mig.MigrationError, "RUBRIC.md 에 없는 질문 문장"):
            mig.migrate(self.conn, RUBRIC, log=lambda *_: None)
        self.assertTrue(mixdb.is_old_judgment_schema(self.conn))         # 아무것도 안 바뀜
        self.assertEqual(self.q("select count(*) from mix.judgments"), 15)


if __name__ == "__main__":
    unittest.main()
