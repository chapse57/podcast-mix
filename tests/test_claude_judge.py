"""판정자 구분(진우/claude)과 claude_judge.py 시험. podcast_test 에서 가짜 벡터로 한다."""

import json

from tests.test_embed import fake_encoder
from tests.test_eval import E5, RUBRIC, DbCase, Scripted, answers

import claude_judge as cj  # noqa: E402
import evaluation as ev  # noqa: E402
import mixdb  # noqa: E402
from embedding import MODELS  # noqa: E402

QWEN = MODELS["qwen3-0.6b"]


class JudgeColumnTests(DbCase):

    def test_old_table_gets_judge_column_and_keeps_scores(self):
        run, _ = self.search(1)
        eids = self.episodes(run)
        self.conn.execute("""
            drop table mix.judgments, mix.judgment_history;
            create table mix.judgments (question_no smallint not null, episode_id bigint not null,
                score smallint not null check (score in (0, 1, 2)), judged_at timestamptz not null default now(),
                primary key (question_no, episode_id));
            create table mix.judgment_history (id bigserial primary key, question_no smallint not null,
                episode_id bigint not null, old_score smallint not null, new_score smallint not null,
                changed_at timestamptz not null default now());""")
        for eid, s in zip(eids, [2, 0, 1, 2, 1]):
            self.conn.execute("insert into mix.judgments (question_no, episode_id, score) values (1, %s, %s)", (eid, s))
        mixdb.ensure_schema(self.conn)                                    # 판정자 칸이 붙는다
        rows = self.conn.execute("select episode_id, judge, score from mix.judgments order by score, episode_id")
        self.assertEqual(sorted(rows), sorted((e, "jinwoo", s) for e, s in zip(eids, [2, 0, 1, 2, 1])))
        mixdb.ensure_schema(self.conn)                                    # 두 번째는 할 일 없음
        ev.save_judgment(self.conn, 1, eids[0], 0, judge=ev.CLAUDE, note="이유")
        self.assertEqual(self.q("select count(*) from mix.judgments"), 6)  # 같은 에피소드에 판정자별로 따로

    def test_claude_never_overwrites_jinwoo(self):
        run, _ = self.search(1)
        e = self.episodes(run)
        ev.save_judgment(self.conn, 1, e[0], 2)                           # 진우
        ev.save_judgment(self.conn, 1, e[0], 0, judge=ev.CLAUDE, note="다르게 봄")
        ev.save_judgment(self.conn, 1, e[0], 1)                           # 진우가 다시 넣어도 그대로
        got = dict(self.conn.execute("select judge, score from mix.judgments where episode_id = %s", (e[0],)))
        self.assertEqual(got, {"jinwoo": 2, "claude": 0})
        with self.assertRaises(ValueError):
            ev.change_judgment(self.conn, 1, e[1], 1)                     # 진우 판정 없는 건 못 바꿈
        ev.save_judgment(self.conn, 1, e[1], 1, judge=ev.CLAUDE, note="x")
        ev.redo_loop(self.conn, 1, *answers(["0"]))                       # redo 는 진우 판정만 보여 준다
        got = dict(self.conn.execute("select judge, score from mix.judgments where episode_id = %s", (e[0],)))
        self.assertEqual(got, {"jinwoo": 0, "claude": 0})
        self.assertEqual(self.q("select judge from mix.judgment_history"), "jinwoo")
        self.assertEqual(self.q("select score from mix.judgments where episode_id = %s and judge = 'claude'",
                                (e[1],)), 1)

    def test_report_fills_with_claude_and_marks(self):
        run, _ = self.search(1)
        e = self.episodes(run)
        for eid, s in zip(e[:3], [2, 2, 1]):
            ev.save_judgment(self.conn, 1, eid, s)                        # 진우 3개
        for eid, s in zip(e, [0, 0, 0, 2, 0]):
            ev.save_judgment(self.conn, 1, eid, s, judge=ev.CLAUDE, note="n")  # claude 5개
        r = {x["run_id"]: x for x in ev.report_rows(self.conn)}[run]
        self.assertEqual(r["scores"], [2, 2, 1, 2, 0])                     # 진우 먼저, 빈 자리만 claude
        self.assertEqual(r["judges"], ["jinwoo"] * 3 + ["claude"] * 2)
        self.assertEqual((r["by_claude"], r["unjudged"], r["verdict"]), (2, 0, ev.FAIL))
        c = {x["run_id"]: x for x in ev.report_rows(self.conn, first=ev.CLAUDE)}[run]
        self.assertEqual(c["scores"], [0, 0, 0, 2, 0])                     # claude 먼저로 보면 전부 claude
        t = ev.compare_table(ev.report_rows(self.conn))
        self.assertEqual(t[(E5.hf_name, "ko", None)][1]["by_claude"], 2)

        import report
        self.assertEqual(report.fmt_scores(r["scores"], r["judges"]), "2 2 1 2* 0*")
        self.assertEqual(report.cell("It's About Time | Time"), "It's About Time \\| Time")

    def test_pending_for_jinwoo_skips_claude_judged(self):
        run, _ = self.search(1)
        e = self.episodes(run)
        ev.save_judgment(self.conn, 1, e[0], 2, judge=ev.CLAUDE, note="n")
        self.assertNotIn((1, e[0]), ev.pending_judgments(self.conn))       # 누구든 매겼으면 진우에게 안 물음
        self.assertIn((1, e[0]), ev.pending_judgments(self.conn, judge=ev.JINWOO))
        a = Scripted(["q"])
        ev.judge_loop(self.conn, a.ask, a.out)
        self.assertIn("판정할 것 (전체) 4개", "\n".join(a.lines))


class ClaudeJudgeToolTests(DbCase):

    def test_verify_cards_have_no_scores(self):
        run, _ = self.search(2)
        e = self.episodes(run)
        for eid, s in zip(e, [2, 1, 0, 1, 2]):
            ev.save_judgment(self.conn, 2, eid, s)
        ev.save_judgment(self.conn, 2, e[0], 2, judge=ev.CLAUDE, note="n")
        targets = cj.verify_targets(self.conn)
        self.assertEqual(sorted(targets), sorted((2, x) for x in e[1:]))   # claude 가 이미 매긴 건 빠짐
        cards = cj.make_cards(self.conn, targets)
        self.assertEqual(len(cards), 4)
        text = json.dumps(cards, ensure_ascii=False)
        self.assertNotIn("score", text)                                    # 진우 점수를 보지 않게
        self.assertEqual(set(cards[0]), {"question_no", "question_ko", "question_en", "episode_id", "show",
                                         "title", "shownote"})
        self.assertEqual(cards[0]["question_ko"], RUBRIC.get(2).ko)
        self.assertLessEqual(len(cards[0]["shownote"]), 401)               # judge.py 화면과 같은 400자

    def test_save_and_agreement(self):
        run, _ = self.search(3)
        e = self.episodes(run)
        jin = [2, 1, 0, 0, 2]
        cla = [2, 2, 0, 1, 0]                                              # 일치 2, 0점 여부 일치 3
        for eid, s in zip(e, jin):
            ev.save_judgment(self.conn, 3, eid, s)
        n = cj.save_claude(self.conn, [{"question_no": 3, "episode_id": eid, "score": s, "note": f"이유{i}"}
                                       for i, (eid, s) in enumerate(zip(e, cla))])
        self.assertEqual(n, 5)
        a = cj.agreement(self.conn)
        self.assertEqual((a["n"], a["exact_count"], a["zero_count"]), (5, 2, 3))
        self.assertAlmostEqual(a["exact"], 0.4)
        self.assertEqual([(m["episode_id"], m["jinwoo"], m["claude"]) for m in a["mismatches"]],
                         sorted([(e[1], 1, 2), (e[3], 0, 1), (e[4], 2, 0)]))
        self.assertTrue(all(m["note"] and m["title"] for m in a["mismatches"]))

    def test_disagree_loop(self):
        run, _ = self.search(1)
        e = self.episodes(run)
        jin = [0, 2, 1, 0, 2]
        cla = [2, 1, 0, 0, 2]          # 0점 여부가 갈린 것: e[0](0↔2), e[2](1↔0)
        for eid, js, cs in zip(e, jin, cla):
            ev.save_judgment(self.conn, 1, eid, js)
            ev.save_judgment(self.conn, 1, eid, cs, judge=ev.CLAUDE, note=f"이유 {eid}")
        self.conn.execute("update public.episodes set description = %s where episode_id = %s",
                          ("Long note. " * 80 + "THE END", e[0]))   # 400자보다 긴 쇼노트
        items = ev.disagreements(self.conn)
        self.assertEqual([x["episode_id"] for x in items], sorted([e[0], e[2]]))

        a = Scripted(["", "x", "2"])   # 첫째 Enter(그대로), 둘째 잘못된 입력 뒤 2
        self.assertEqual(ev.disagree_loop(self.conn, a.ask, a.out), 1)
        text = "\n".join(a.lines)
        self.assertIn("0점 여부가 갈린 것 2개: ① 2개", text)
        self.assertIn("THE END", text)                                   # 쇼노트 전문
        for it in items:
            self.assertIn(f"진우 점수: {it['jinwoo']}   claude 점수: {it['claude']}   claude 이유: 이유 {it['episode_id']}",
                          text)
        self.assertIn("쇼노트가 짧거나 일반적이어도 에피소드 내용 문장이 있으면 공통 0 아님", text)  # 새 기준 줄
        scores = dict(self.conn.execute("select episode_id, score from mix.judgments where judge = 'jinwoo'"))
        first, second = items[0]["episode_id"], items[1]["episode_id"]
        self.assertEqual(scores[first], items[0]["jinwoo"])              # Enter 는 그대로
        self.assertEqual(scores[second], 2)
        self.assertEqual(self.conn.execute("select question_no, episode_id, judge, old_score, new_score "
                                           "from mix.judgment_history").fetchall(),
                         [(1, second, "jinwoo", items[1]["jinwoo"], 2)])
        claude = dict(self.conn.execute("select episode_id, score from mix.judgments where judge = 'claude'"))
        self.assertEqual(claude, dict(zip(e, cla)))                      # claude 판정은 그대로
        still = sorted(x for x in (first, second) if (scores[x] == 0) != (claude[x] == 0))
        self.assertEqual([x["episode_id"] for x in ev.disagreements(self.conn)], still)  # 맞춰진 건 빠짐

    def test_save_skip_unknown(self):
        run, _ = self.search(1)
        e = self.episodes(run)
        items = [{"question_no": 1, "episode_id": e[0], "score": 2, "note": "a"},
                 {"question_no": 1, "episode_id": 1, "score": 0, "note": "검색에 없음"}]
        with self.assertRaises(ValueError):
            cj.save_claude(self.conn, items)
        self.assertEqual(self.q("select count(*) from mix.judgments"), 0)         # 하나도 안 넣음
        said = []
        self.assertEqual(cj.save_claude(self.conn, items, skip_unknown=True, out=said.append), 1)
        self.assertIn("(1, 1)", said[0])

    def test_save_validates(self):
        run, _ = self.search(1)
        e = self.episodes(run)
        bad = [
            [{"question_no": 1, "episode_id": 123, "score": 1, "note": "n"}],      # 검색 기록에 없음
            [{"question_no": 1, "episode_id": e[0], "score": 3, "note": "n"}],     # 점수 범위
            [{"question_no": 1, "episode_id": e[0], "score": 1, "note": " "}],     # 이유 없음
        ]
        for items in bad:
            with self.subTest(items=items), self.assertRaises(ValueError):
                cj.save_claude(self.conn, items)
        self.assertEqual(self.q("select count(*) from mix.judgments"), 0)   # 하나도 안 들어감

    def test_qwen_targets_scope(self):
        mixdb.embed_episodes(self.conn, QWEN, fake_encoder(QWEN.dim), self.ids, mixdb.latest_snapshot_id(self.conn))
        enc = fake_encoder(QWEN.dim, salt="q")

        def qsearch(no, exclude=None, version=None, text=None):
            run, _ = ev.search_with_vector(self.conn, QWEN, enc([text or RUBRIC.get(no).ko])[0],
                                           RUBRIC.get(no).ko, 5, "ko", no, exclude)
            if version:
                self.conn.execute("update mix.eval_runs set filter_version = %s where run_id = %s", (version, run))
            return run

        plain = qsearch(1)
        top = self.episodes(plain)
        v1 = qsearch(1, exclude=dict.fromkeys(top), version=1)              # 옛 판: 6~10위
        v2 = qsearch(2, exclude={})
        self.search(1, vec_text="e5 는 빼야 함")                             # 다른 모델
        ev.save_judgment(self.conn, 1, top[0], 2)                           # 진우가 매긴 건 빠짐
        got = set(cj.qwen_targets(self.conn))
        expect = {(1, x) for x in top[1:]} | {(2, x) for x in self.episodes(v2)}
        self.assertEqual(got, expect)
        self.assertTrue({(1, x) for x in self.episodes(v1)}.isdisjoint(got))


if __name__ == "__main__":
    import unittest
    unittest.main()
