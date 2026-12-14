"""sync_from_server.py 시험. 실제 서버 대신 가짜 원격 출력과 가짜 덤프를 쓴다.

가짜 덤프는 PC `podcast` DB에서 뜬다(읽기만). 복원은 같은 컨테이너의 시험 DB(기본 `podcast_test`)에만 한다.
"""

import contextlib
import hashlib
import io
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.pgtest import (DUMP_DIR, SOURCE_DB, TEST_DB, FakeServer, check_container, counts_of,
                          docker_psql, dump_name, fake_output, make_src_dump, md5_of, reset_test_db, s,
                          write_test_conf)

SRC_DUMP = DUMP_DIR / dump_name("test-src.dump")
BROKEN_DUMP = DUMP_DIR / dump_name("test-broken.dump")
EDITED_TABLE = "show_snapshots"  # 바탕 상태에서 몇 줄 지워 서버와 다르게 만들 표


class SyncTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        check_container()
        data = make_src_dump(SRC_DUMP)
        # 복원 도중 실패용: 목차는 멀쩡하고 데이터 중간에서 끊긴 덤프
        BROKEN_DUMP.write_bytes(data[: int(len(data) * 0.6)])
        cls.server_counts = counts_of(SOURCE_DB)
        assert cls.server_counts[EDITED_TABLE] > 5

    @classmethod
    def tearDownClass(cls):
        for p in (SRC_DUMP, BROKEN_DUMP):
            p.unlink(missing_ok=True)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.conf = self.tmp / "sync.conf"
        self.cfg = write_test_conf(self.conf)
        self.reset_test_db()
        self.before = self.fingerprint()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        for p in DUMP_DIR.glob(dump_name("test-sync-*.dump")):
            p.unlink()

    # ---------- 바탕 상태 ----------

    def reset_test_db(self):
        reset_test_db(self.cfg, SRC_DUMP)
        # 서버와 다른 '이전' 상태로 만든다 + PC에서만 쓰는 mix 표
        docker_psql(f"delete from public.{EDITED_TABLE} where ctid in "
                    f"(select ctid from public.{EDITED_TABLE} limit 5);"
                    "create schema mix; create table mix.keep (x int); insert into mix.keep values (42);",
                    TEST_DB)

    def fingerprint(self):
        """public 이 그대로인지 보는 지문: 표마다 행 수 + 손댄 표의 내용 해시."""
        digest = docker_psql(f"select md5(string_agg(t::text, ',' order by t::text)) from public.{EDITED_TABLE} t",
                             TEST_DB).strip()
        return counts_of(TEST_DB), digest

    def snapshot_rows(self):
        exists = docker_psql("select to_regclass('mix.snapshots') is not null", TEST_DB).strip()
        if exists != "t":
            return []
        out = docker_psql("select id, dump_file, md5, bytes, server_counts::text from mix.snapshots order by id",
                          TEST_DB)
        return [line.split("\t") for line in out.splitlines() if line]

    def run_main(self, fake):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = s.main(["--config", str(self.conf)], runner=fake.runner, fetcher=fake.fetcher)
        out = buf.getvalue()
        return rc, out.rstrip("\n").splitlines()[-1], out

    def normal_server(self, name=dump_name("test-sync-ok.dump")):
        return FakeServer.normal(name, SRC_DUMP, self.server_counts)

    def assert_unchanged(self):
        self.assertEqual(self.fingerprint(), self.before, "PC public 이 바뀌었음")
        self.assertEqual(self.snapshot_rows(), [], "실패했는데 mix.snapshots 에 기록됨")

    # ---------- 합격 기준 1, 5, 6 ----------

    def test_1_normal_sync(self):
        self.assertNotEqual(self.before[0], self.server_counts)  # 시험이 의미 있으려면 처음엔 달라야 함
        rc, last, out = self.run_main(self.normal_server())
        self.assertEqual(rc, 0, out)
        self.assertRegex(last, r"^== 동기화 합격 \(snapshot \d+\) ==$")
        self.assertEqual(counts_of(TEST_DB), self.server_counts)
        rows = self.snapshot_rows()
        self.assertEqual(len(rows), 1)
        snap_id, dump_file, md5, size, counts_json = rows[0]
        self.assertIn(f"snapshot {snap_id}", last)
        self.assertEqual((dump_file, md5, int(size)),
                         (dump_name("test-sync-ok.dump"), md5_of(SRC_DUMP), SRC_DUMP.stat().st_size))
        self.assertEqual(s.json.loads(counts_json), self.server_counts)

        # 두 번째 동기화: 기록이 한 줄 더 쌓인다
        rc, last, out = self.run_main(self.normal_server(dump_name("test-sync-ok2.dump")))
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.snapshot_rows()), 2)

    def test_5_mix_kept_and_no_py_schemas(self):
        rc, last, out = self.run_main(self.normal_server())
        self.assertEqual(rc, 0, out)
        self.assertEqual(docker_psql("select x from mix.keep", TEST_DB).strip(), "42")
        schemas = docker_psql("select nspname from pg_namespace where nspname in ('py','pyref')", TEST_DB)
        self.assertEqual(schemas.strip(), "")

    def test_6_reader_can_read_all_public_tables(self):
        rc, last, out = self.run_main(self.normal_server())
        self.assertEqual(rc, 0, out)
        tables = docker_psql("select table_name from information_schema.tables where table_schema='public' "
                             "order by 1", TEST_DB).split()
        self.assertTrue(set(self.server_counts) <= set(tables))
        for t in tables:
            with self.subTest(table=t):
                n = docker_psql(f'select count(*) from public."{t}"', TEST_DB, user="podcast_reader").strip()
                self.assertTrue(n.isdigit())

    # ---------- 합격 기준 2, 3, 4 ----------

    def test_2_remote_counts_changed(self):
        output = ("[sudo] password for jinnu: \r\n"
                  "ERROR 덤프 전후 행 수가 다름 (수집 중이었음). 잠시 뒤 다시 돌릴 것\r\n")
        fake = FakeServer(1, output, SRC_DUMP)
        rc, last, out = self.run_main(fake)
        self.assertEqual(rc, 1)
        self.assertRegex(last, r"^== 실패: 서버: 덤프 전후 행 수가 다름.* ==$")
        self.assertFalse(fake.fetched, "실패했는데 덤프를 받으러 감")
        self.assert_unchanged()

    def test_2b_remote_failed_without_reason(self):
        rc, last, out = self.run_main(FakeServer(255, "ssh: connect to host ... refused\r\n", SRC_DUMP))
        self.assertEqual(rc, 1)
        self.assertEqual(last, "== 실패: 원격 스크립트 실패 (종료 코드 255) ==")
        self.assert_unchanged()

    def test_3_md5_mismatch(self):
        fake = FakeServer(0, fake_output(dump_name("test-sync-md5.dump"), SRC_DUMP.stat().st_size, "0" * 32,
                                         self.server_counts), SRC_DUMP)
        rc, last, out = self.run_main(fake)
        self.assertEqual(rc, 1)
        self.assertRegex(last, r"^== 실패: md5가 다름")
        self.assertFalse((DUMP_DIR / dump_name("test-sync-md5.dump")).exists(), "틀린 파일이 남아 있음")
        self.assert_unchanged()

    def test_3_size_mismatch(self):
        fake = FakeServer(0, fake_output(dump_name("test-sync-size.dump"), SRC_DUMP.stat().st_size + 1, md5_of(SRC_DUMP),
                                         self.server_counts), SRC_DUMP)
        rc, last, out = self.run_main(fake)
        self.assertEqual(rc, 1)
        self.assertRegex(last, r"^== 실패: 크기가 다름")
        self.assert_unchanged()

    def test_4_restore_fails_midway(self):
        # 파일 검증은 통과하지만(서버도 같은 깨진 파일) 데이터 중간에서 끊긴 덤프
        fake = FakeServer(0, fake_output(dump_name("test-sync-broken.dump"), BROKEN_DUMP.stat().st_size, md5_of(BROKEN_DUMP),
                                         self.server_counts), BROKEN_DUMP)
        rc, last, out = self.run_main(fake)
        self.assertEqual(rc, 1)
        self.assertRegex(last, r"^== 실패: PC 복원 실패")
        self.assert_unchanged()

    def test_4b_mix_foreign_key_blocks_restore(self):
        # CLAUDE.md 규칙의 이유: mix 표가 public 표에 외래 키를 걸면 복원이 막힌다. 그래도 PC는 그대로
        docker_psql("create table mix.bad as select trackid from public.shows limit 0;"
                    "alter table mix.bad add foreign key (trackid) references public.shows;", TEST_DB)
        rc, last, out = self.run_main(self.normal_server())
        self.assertEqual(rc, 1)
        self.assertRegex(last, r"^== 실패: PC 복원 실패")
        self.assert_unchanged()

    def test_extra_table_on_pc_stops_before_restore(self):
        docker_psql("create table public.only_on_pc (x int);", TEST_DB)
        self.before = self.fingerprint()
        fake = self.normal_server()
        rc, last, out = self.run_main(fake)
        self.assertEqual(rc, 1)
        self.assertRegex(last, r"^== 실패: PC public에 서버에 없는 표가 있음: only_on_pc")
        self.assertFalse(fake.fetched)
        self.assert_unchanged()


class ParseTests(unittest.TestCase):
    """원격 출력 해석. DB 없이 돈다."""

    COUNTS = {"episodes": 7654, "shows": 49}

    def test_crlf_and_sudo_noise(self):
        r = s.parse_remote_output(fake_output("podcast-20261213T000000Z.dump", 123, "a" * 32, self.COUNTS))
        self.assertEqual(r.counts, self.COUNTS)
        self.assertEqual(r.file, "/home/jinnu/devcopy/podcast-20261213T000000Z.dump")
        self.assertEqual((r.size, r.md5), (123, "a" * 32))

    def test_lf_only(self):
        r = s.parse_remote_output(fake_output("p.dump", 1, "b" * 32, self.COUNTS, newline="\n"))
        self.assertEqual(r.counts, self.COUNTS)

    def test_missing_md5(self):
        text = "COUNT shows 1\r\nFILE /x/p.dump\r\nBYTES 3\r\n"
        with self.assertRaisesRegex(s.SyncError, "MD5"):
            s.parse_remote_output(text)

    def test_no_counts(self):
        with self.assertRaisesRegex(s.SyncError, "COUNT"):
            s.parse_remote_output("FILE /x/p.dump\r\nBYTES 3\r\nMD5 " + "c" * 32 + "\r\n")

    def test_error_line_wins(self):
        text = fake_output("p.dump", 1, "b" * 32, self.COUNTS) + "ERROR pg_restore --list 실패\r\n"
        with self.assertRaisesRegex(s.SyncError, "^서버: pg_restore --list 실패$"):
            s.parse_remote_output(text)

    def test_bad_file_name(self):
        with self.assertRaisesRegex(s.SyncError, "FILE"):
            s.parse_remote_output(fake_output("../evil; rm -rf.dump", 1, "b" * 32, self.COUNTS))

    def test_verify_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.dump"
            p.write_bytes(b"\x00\x01\r\n\x1a")  # \r\n·EOF 바이트가 그대로여야 함
            s.verify_file(p, 5, hashlib.md5(b"\x00\x01\r\n\x1a").hexdigest())
            with self.assertRaisesRegex(s.SyncError, "크기"):
                s.verify_file(p, 6, "0" * 32)
            with self.assertRaisesRegex(s.SyncError, "md5"):
                s.verify_file(p, 5, "0" * 32)


if __name__ == "__main__":
    unittest.main()
