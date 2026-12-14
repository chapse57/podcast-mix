"""시험 DB 이름을 환경 변수로 받는 것 시험. DB 에는 닿지 않는다(모듈만 불러 본다)."""

import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_db_of(value):
    env = dict(os.environ)
    env.pop("PODCAST_TEST_DB", None)
    env["PYTHONIOENCODING"] = "utf-8"  # 자식 오류 글을 utf-8 로 (Windows 기본은 cp949)
    if value is not None:
        env["PODCAST_TEST_DB"] = value
    r = subprocess.run([sys.executable, "-c", "from tests import pgtest as p; print(p.TEST_DB, p.dump_name('x.dump'))"],
                       cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8")
    return r.returncode, r.stdout.strip(), r.stderr


class TestDbNameTests(unittest.TestCase):

    def test_default(self):
        for value in (None, ""):
            with self.subTest(value=value):
                rc, out, err = test_db_of(value)
                if (ROOT / ".git").is_file():  # worktree: 기본값(원래 폴더의 podcast_test)은 막아야 함
                    self.assertNotEqual(rc, 0)
                    self.assertIn("worktree 에서는 PODCAST_TEST_DB", err)
                else:
                    self.assertEqual((rc, out), (0, "podcast_test podcast_test-x.dump"))

    def test_agent_names(self):
        for name in ("podcast_test_mcp", "podcast_test_harness"):
            with self.subTest(name=name):
                self.assertEqual(test_db_of(name)[:2], (0, f"{name} {name}-x.dump"))

    def test_rejects_other_names(self):
        for name in ("podcast", "postgres", "podcast_testx", "podcast_test_MCP", "podcast_test; drop database podcast"):
            with self.subTest(name=name):
                rc, out, err = test_db_of(name)
                self.assertNotEqual(rc, 0)
                self.assertIn("PODCAST_TEST_DB", err)


if __name__ == "__main__":
    unittest.main()
