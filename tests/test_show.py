"""쇼 정보(채널 이름·장르·소개글)를 붙인 임베딩(e5_show)과 비교 보고 시험.

- RSS 소개글 뽑기: HTML 정리, 가장 긴 설명, 대본 링크 세기, 깨진 피드·받기 실패는 ok=false 로 남김
- 임베딩 글: 에피소드 글 뒤에 'Show: … Genre: …' + 소개글 앞 400자(링크·홍보 문장 뺌)
- mix.show_info 넣기, e5_show 벡터는 기존 e5 와 다른 표·다른 모델 이름
- 거르기 규칙 끄기(short): 기록, 보고에서 따로 칸, 거름v2 였으면 빠졌을 것 ^ 표시, 한 채널 최대 개수
시험 DB(PODCAST_TEST_DB)에서 한다.
"""

import contextlib
import io
import unittest

from tests.test_embed import fake_encoder
from tests.test_eval import E5, RUBRIC, DbCase

import embedding  # noqa: E402
import evaluation as ev  # noqa: E402
import fetch_show_rss as fr  # noqa: E402
import load_show_info  # noqa: E402
import mixdb  # noqa: E402
import report  # noqa: E402
import textfilter  # noqa: E402

SHOW = embedding.MODELS["e5_show"]

FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"
     xmlns:podcast="https://podcastindex.org/namespace/1.0">
<channel>
 <title>Laugh Hour</title>
 <description>Short one.</description>
 <itunes:summary><![CDATA[<p>Two comedians &amp; friends<br/>talk about <b>everything</b>.</p>]]></itunes:summary>
 <item><title>A</title><podcast:transcript url="https://x/t.vtt" type="text/vtt"/></item>
 <item><title>B</title></item>
</channel></rss>"""


class FeedTests(unittest.TestCase):

    def test_parse_feed(self):
        desc, has_tr, n = fr.parse_feed(FEED)
        self.assertEqual(desc, "Two comedians & friends talk about everything .")
        self.assertEqual((has_tr, n), (True, 1))
        no_tr = FEED.replace(b'<podcast:transcript url="https://x/t.vtt" type="text/vtt"/>', b"")
        self.assertEqual(fr.parse_feed(no_tr)[1:], (False, 0))
        with self.assertRaises(ValueError):
            fr.parse_feed(b"<html>not a feed")
        with self.assertRaises(ValueError):
            fr.parse_feed(b"<rss><nochannel/></rss>")

    def test_fetch_show_keeps_failures(self):
        def getter(url):
            if "bad" in url:
                raise OSError("HTTP Error 404: Not Found")
            if "empty" in url:
                return b"<rss><channel><title>x</title></channel></rss>"
            return FEED
        res = fr.fetch_all([(1, "Good", "https://good/feed"), (2, "Bad", "https://bad/feed"),
                            (3, "Empty", "https://empty/feed"), (4, "None", "")], getter, workers=2)
        self.assertEqual([r["ok"] for r in res], [True, False, False, False])
        self.assertIn("404", res[1]["error"])
        self.assertIn("비어", res[2]["error"])
        self.assertIn("rssurl", res[3]["error"])
        lines = fr.summarize(res)
        self.assertIn("받음 1, 실패 3", lines[0])
        self.assertIn("1개", lines[1])                                  # 대본 링크 있는 채널
        self.assertTrue(any("Bad (2)" in x for x in lines))             # 실패 채널 이름을 숨기지 않음


class TextTests(unittest.TestCase):

    def test_show_text(self):
        long = "Great talk. " * 60 + "Follow us on Instagram @laugh. Visit https://laugh.example.com today."
        t = embedding.show_text(" Laugh  Hour ", "Comedy", long)
        self.assertTrue(t.startswith("Show: Laugh Hour. Genre: Comedy. Great talk."))
        self.assertNotIn("instagram", t.lower())                         # 홍보·링크 문장은 뺌
        self.assertLessEqual(len(t) - len("Show: Laugh Hour. Genre: Comedy. "), embedding.SHOW_DESC_MAX_CHARS)
        self.assertEqual(embedding.show_text("S", None, "Visit https://x.com"), "Show: S. Visit https://x.com")
        self.assertEqual(embedding.show_text(None, None, None), "")

    def test_doc_text_show(self):
        base = embedding.doc_text("Ep 1", "Notes about love.")
        self.assertEqual(embedding.doc_text_show("Ep 1", "Notes about love.", "S", "Relationships", "About love."),
                         base + "\nShow: S. Genre: Relationships. About love.")
        self.assertEqual(embedding.doc_text_show("Ep 1", "Notes about love.", None, None, None), base)

    def test_spec(self):
        self.assertIs(embedding.get_spec("e5_show"), SHOW)
        self.assertEqual(SHOW.hf_name, E5.hf_name)                       # 같은 모델 파일
        self.assertNotEqual(SHOW.name, E5.name)                          # DB 에는 다른 이름
        self.assertNotEqual(SHOW.table, E5.table)
        self.assertEqual(E5.name, E5.hf_name)                            # 기존 기록과 같은 이름


class ShowDbTests(DbCase):

    def setUp(self):
        super().setUp()
        self.shows = [r[0] for r in self.conn.execute(
            "select distinct show_trackid from public.episodes where episode_id = any(%s) order by 1",
            (self.ids,))]
        items = [{"trackid": t, "rssurl": f"https://feed/{t}", "ok": True, "description": f"About show {t}.",
                  "has_transcript": False, "error": None, "fetched_at": "2026-12-14T15:00:00+09:00"}
                 for t in self.shows[1:]]
        items.append({"trackid": self.shows[0], "rssurl": "https://feed/x", "ok": False, "description": "",
                      "has_transcript": False, "error": "404", "fetched_at": None})
        items.append({"trackid": 1, "rssurl": "https://feed/none", "ok": True, "description": "x"})
        n, ok, unknown = load_show_info.load(self.conn, items)
        self.assertEqual((n, ok, unknown), (len(self.shows), len(self.shows) - 1, [1]))
        self.assertEqual(load_show_info.load(self.conn, items)[0], n)    # 다시 넣어도 덮어씀
        self.assertEqual(self.q("select count(*) from mix.show_info"), len(self.shows))

    def test_texts_and_vectors(self):
        texts = dict(mixdb.episode_texts(self.conn, self.ids, SHOW))
        plain = dict(mixdb.episode_texts(self.conn, self.ids))
        show_of = dict(self.conn.execute("select episode_id, show_trackid from public.episodes "
                                         "where episode_id = any(%s)", (self.ids,)).fetchall())
        for eid in self.ids:
            self.assertTrue(texts[eid].startswith(plain[eid] + "\nShow: "))
            has_desc = f"About show {show_of[eid]}." in texts[eid]
            self.assertEqual(has_desc, show_of[eid] != self.shows[0])    # 못 받은 채널은 이름·장르만
        mixdb.embed_episodes(self.conn, SHOW, fake_encoder(SHOW.dim), self.ids, mixdb.latest_snapshot_id(self.conn))
        self.assertEqual(self.q(f"select count(*) from mix.{SHOW.table} where model = %s", (SHOW.name,)),
                         len(self.ids))
        self.assertEqual(self.q(f"select count(*) from mix.{E5.table}"), len(self.ids))  # 기존 e5 그대로
        total = self.q("select count(*) from public.episodes")
        self.assertEqual(mixdb.count_missing(self.conn, SHOW), total - len(self.ids))

    def test_skip_short_column_and_marks(self):
        mixdb.embed_episodes(self.conn, SHOW, fake_encoder(SHOW.dim), self.ids, mixdb.latest_snapshot_id(self.conn))
        full = textfilter.excluded_episodes(self.conn)
        noshort = textfilter.excluded_episodes(self.conn, ("short",))
        self.assertTrue(all(r == "not_en" for r in noshort.values()))
        self.assertEqual(noshort, {e: r for e, r in full.items() if r == "not_en"})
        with self.assertRaises(ValueError):
            textfilter.excluded_episodes(self.conn, ("nope",))
        shorts = [e for e in self.ids if full.get(e) == "short"]
        if not shorts:  # 시험 표본에 '내용 짧음'이 없으면 하나 넣는다
            shorts = [self.conn.execute("select episode_id from unnest(%s::bigint[]) x(episode_id) limit 1",
                                        ([e for e, r in full.items() if r == "short"],)).fetchone()[0]]
            mixdb.embed_episodes(self.conn, SHOW, fake_encoder(SHOW.dim), shorts, mixdb.latest_snapshot_id(self.conn))
        target = shorts[0]
        enc = fake_encoder(SHOW.dim)
        qvec = enc([dict(mixdb.episode_texts(self.conn, [target], SHOW))[target]])[0]   # target 이 1위가 되게
        q = RUBRIC.get(2).en

        e5_run, _ = ev.search_with_vector(self.conn, E5, fake_encoder(E5.dim)([q])[0], q, 5, "en", 2, full)
        new1, rows1 = ev.search_with_vector(self.conn, SHOW, qvec, q, 5, "en", 2, full)
        new2, rows2 = ev.search_with_vector(self.conn, SHOW, qvec, q, 5, "en", 2, noshort, filter_skip="short")
        self.assertNotIn(target, [r[1] for r in rows1])
        self.assertEqual(rows2[0][1], target)
        self.assertEqual(self.q("select distinct filter_skip from mix.eval_runs where run_id = %s", (new2,)), "short")
        self.assertIsNone(self.q("select distinct filter_skip from mix.eval_runs where run_id = %s", (new1,)))
        self.assertEqual(self.q("select distinct model from mix.eval_runs where run_id = %s", (new1,)), SHOW.name)
        with self.assertRaises(ValueError):
            ev.search_with_vector(self.conn, SHOW, qvec, q, 5, "en", 2, None, filter_skip="short")

        table = ev.compare_table(ev.report_rows(self.conn))
        v = textfilter.VERSION
        cols = {(E5.name, "en", v), (SHOW.name, "en", v), (SHOW.name, "en (short 끔)", v)}
        self.assertEqual(set(table), cols)                                 # 끈 실행은 따로 칸
        x = table[(SHOW.name, "en (short 끔)", v)][2]
        self.assertEqual(x["run_id"], new2)
        shows = [self.q("select show_trackid from public.episodes where episode_id = %s", (e,))
                 for e in x["episode_ids"]]
        self.assertEqual(x["channel_max"], max(shows.count(s) for s in shows))

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            report.print_summary(table)
            report.print_show_compare(self.conn, table)
        out = buf.getvalue()
        self.assertIn("채널최대", out)
        self.assertIn("## 쇼 정보 비교", out)
        line = [ln for ln in out.splitlines() if ln.startswith("| ②") and "^" in ln]
        self.assertEqual(len(line), 1)                                     # 비교 표의 ② 줄, 새2 칸에만 ^
        self.assertTrue(line[0].split(" | ")[3].startswith("?^"))          # 1위(target, 미판정)에 ^
        title = self.q("select title from public.episodes where episode_id = %s", (target,))
        self.assertIn(report.cell(title), out.split("### 새2 에서")[1])
        self.assertIn("내용 짧음", out.split("### 새2 에서")[1])

    def test_channel_max(self):
        self.assertEqual(ev.channel_max([1, 2, 1, 3, 1]), 3)
        self.assertEqual(ev.channel_max([None, None, 2]), 1)
        self.assertEqual(ev.channel_max([]), 0)


if __name__ == "__main__":
    unittest.main()
