"""시험 DB 잠금 시험(tests/dblock.py).

잠금은 이름으로만 건다. 시험 DB 를 실제로 만들거나 지우지 않는다(이름에 pid 를 붙여 다른 시험과 안 겹친다).
다른 프로세스가 잠금을 쥔 상태는 `python -m tests.dblock 이름` 하위 프로세스로 만든다.
기록은 임시 harness.log(HARNESS_LOG)에 한다.
"""

import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import dblock
from tests.pgtest import check_container

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable


class LockCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        check_container()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "harness.log"
        self.db = f"podcast_test_lk{os.getpid()}_{self._testMethodName[-12:].lower()}"
        self.env = dict(os.environ, HARNESS_LOG=str(self.log), PYTHONIOENCODING="utf-8",
                        PODCAST_TEST_LOCK_POLL="0.3")
        self.procs = []
        # 이 프로세스 안의 기록도 임시 파일로
        p = mock.patch.object(dblock.hc, "LOG", self.log)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        for pr in self.procs:
            if pr.poll() is None:
                pr.kill()
            pr.wait(timeout=30)
            for f in (pr.stdin, pr.stdout, pr.stderr):
                if f:
                    f.close()
        dblock.release(self.db)
        dblock._gave_up.pop(self.db, None)
        self.tmp.cleanup()

    def holder_proc(self, wait=None):
        env = dict(self.env)
        if wait is not None:
            env["PODCAST_TEST_LOCK_WAIT"] = str(wait)
        pr = subprocess.Popen([PY, "-m", "tests.dblock", self.db], cwd=ROOT, env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.procs.append(pr)
        return pr

    def wait_held(self, pr, timeout=60):
        line = pr.stdout.readline().decode("utf-8").strip()
        self.assertEqual(line, "HELD", pr.stderr.read().decode("utf-8") if pr.poll() is not None else "")

    def log_text(self):
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""


class LockTests(LockCase):
    def test_busy_says_who_and_stops(self):
        a = self.holder_proc()
        self.wait_held(a)
        out = io.StringIO()
        t0 = time.monotonic()
        with self.assertRaises(dblock.LockBusy) as cm:
            dblock.acquire(self.db, wait=1.5, out=out)
        self.assertGreaterEqual(time.monotonic() - t0, 1.4)
        msg = str(cm.exception)
        self.assertIn(str(ROOT), msg)               # 어느 폴더
        self.assertRegex(msg, r"\(pid \d+, ")          # 어느 프로세스(venv python 은 런처라 Popen pid 와 다를 수 있다)
        self.assertIn(time.strftime("%Y-%m-%d"), msg)   # 이 PC 날짜로
        self.assertRegex(msg, r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d 시작")   # 언제 시작
        self.assertIn("지우지 않았다", msg)
        self.assertIn("기다림", out.getvalue())
        log = self.log_text()
        self.assertIn("| 잠금 | 기다림 |", log)
        self.assertIn("| 잠금 | 멈춤 |", log)
        # 한 번 멈춘 DB 는 다음 묶음에서 또 기다리지 않고 바로 멈춘다(묶음마다 10분씩 기다리지 않게)
        t0 = time.monotonic()
        with self.assertRaises(dblock.LockBusy):
            dblock.acquire(self.db, wait=30, out=io.StringIO())
        self.assertLess(time.monotonic() - t0, 1)

    def test_waits_then_gets_lock_when_other_finishes(self):
        a = self.holder_proc()
        self.wait_held(a)
        b = self.holder_proc(wait=60)        # 같은 DB 를 원하는 두 번째 시험
        time.sleep(1.5)
        self.assertIsNone(b.poll(), "두 번째는 기다려야 한다")
        a.stdin.close()                      # 첫 번째 시험이 끝남
        self.wait_held(b)
        b.stdin.close()
        b.wait(timeout=30)
        err = b.stderr.read().decode("utf-8")
        self.assertIn("기다림", err)
        self.assertIn("잠금 얻음", err)
        log = self.log_text()
        self.assertIn("| 잠금 | 기다림 |", log)
        self.assertIn("| 잠금 | 얻음 |", log)

    def test_killed_holder_leaves_no_lock(self):
        a = self.holder_proc()
        self.wait_held(a)
        a.kill()                             # 시험이 죽음
        a.wait(timeout=30)
        conn = dblock.acquire(self.db, wait=20, out=io.StringIO())
        self.assertIsNotNone(conn)

    def test_same_process_reuses_lock(self):
        c1 = dblock.acquire(self.db, wait=1, out=io.StringIO())
        c2 = dblock.acquire(self.db, wait=1, out=io.StringIO())
        self.assertIs(c1, c2)
        b = self.holder_proc(wait=0.5)       # 다른 프로세스는 못 얻는다
        b.wait(timeout=60)
        self.assertNotEqual(b.returncode, 0)
        self.assertIn("멈춤", b.stderr.read().decode("utf-8"))
        dblock.release(self.db)
        c = self.holder_proc(wait=10)        # 풀면 얻는다
        self.wait_held(c)


class ResetOrderTests(unittest.TestCase):
    def test_reset_locks_before_drop(self):
        from tests import pgtest
        calls = []
        cfg = mock.Mock(db_name=pgtest.TEST_DB)
        with mock.patch.object(pgtest.dblock, "acquire", side_effect=lambda db: calls.append(("lock", db))), \
                mock.patch.object(pgtest, "docker_psql", side_effect=lambda sql, db: calls.append(("sql", sql))), \
                mock.patch.object(pgtest.s, "pc_restore"):
            pgtest.reset_test_db(cfg, Path("x.dump"))
        self.assertEqual(calls[0], ("lock", pgtest.TEST_DB))
        self.assertIn("drop database", calls[1][1])

    def test_busy_lock_means_no_drop(self):
        from tests import pgtest
        cfg = mock.Mock(db_name=pgtest.TEST_DB)
        with mock.patch.object(pgtest.dblock, "acquire", side_effect=dblock.LockBusy("x")), \
                mock.patch.object(pgtest, "docker_psql") as psql:
            with self.assertRaises(dblock.LockBusy):
                pgtest.reset_test_db(cfg, Path("x.dump"))
        psql.assert_not_called()

    def test_write_conf_locks(self):
        from tests import pgtest
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(pgtest.dblock, "acquire") as acq:
            pgtest.write_test_conf(Path(tmp) / "sync.conf")
        acq.assert_called_once_with(pgtest.TEST_DB)

    def test_src_dump_locks_before_writing(self):
        # 덤프 파일 이름도 시험 DB 를 따른다: 잠금이 바쁘면 덤프를 뜨지도(덮어쓰지도) 않는다
        from tests import pgtest
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(pgtest.dblock, "acquire", side_effect=dblock.LockBusy("x")), \
                mock.patch.object(pgtest.subprocess, "run") as run:
            with self.assertRaises(dblock.LockBusy):
                pgtest.make_src_dump(Path(tmp) / "x.dump")
            self.assertFalse((Path(tmp) / "x.dump").exists())
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
