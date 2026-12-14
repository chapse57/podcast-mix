"""new_worktree.py 시험. 임시 폴더에 가짜 저장소를 만들어 한다(진짜 저장소·worktree 는 건드리지 않음).

- 폴더 ..\\<저장소>-<이름>, 브랜치 agent-<이름>, .venv·.hf-cache·dump 연결, settings.local.json 시험 DB
- 이미 있는 폴더·브랜치면 멈춘다. 이름 규칙
- 뒷정리는 연결을 먼저 지운다(원래 폴더 내용이 지워지지 않는지도 본다)
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import new_worktree as nw


def run(cwd, *args):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


class NewWorktreeTests(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "repo"
        self.root.mkdir()
        run(self.root, "git", "init", "-q", "-b", "main")
        run(self.root, "git", "config", "user.email", "t@example.invalid")
        run(self.root, "git", "config", "user.name", "t")
        (self.root / ".gitignore").write_text(".venv/\n.hf-cache/\ndump/\n", encoding="utf-8")
        run(self.root, "git", "add", ".gitignore")
        run(self.root, "git", "commit", "-q", "-m", "init")
        for d in nw.LINKS:
            (self.root / d).mkdir()
            (self.root / d / "keep.txt").write_text(d, encoding="utf-8")
        self.lines = []

    def tearDown(self):
        for wt in self.tmp.glob("repo-*"):
            for d in nw.LINKS:                     # 연결 먼저 (rmdir 은 연결만 지운다)
                if nw.is_junction(wt / d):
                    os.rmdir(wt / d)
        for d in nw.LINKS:                         # 원래 폴더 내용이 남아 있어야 한다
            self.assertTrue((self.root / d / "keep.txt").exists(), d)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_create(self):
        folder, branch, db = nw.create("demo", root=self.root, out=self.lines.append)
        self.assertEqual((folder, branch, db), (self.tmp / "repo-demo", "agent-demo", "podcast_test_demo"))
        head = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=folder, capture_output=True,
                              text=True).stdout.strip()
        self.assertEqual(head, "agent-demo")
        for d in nw.LINKS:
            self.assertTrue(nw.is_junction(folder / d), d)
            self.assertEqual((folder / d / "keep.txt").read_text(encoding="utf-8"), d)
        s = json.loads((folder / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
        self.assertEqual(s, {"env": {"PODCAST_TEST_DB": "podcast_test_demo"}})
        status = subprocess.run(["git", "status", "--porcelain", "--ignored=no"], cwd=folder, capture_output=True,
                                text=True).stdout
        self.assertNotIn(".venv", status)
        self.assertNotIn("dump", status)
        with self.assertRaises(SystemExit):        # 두 번째는 멈춤
            nw.create("demo", root=self.root, out=self.lines.append)

    def test_existing_branch_stops(self):
        run(self.root, "git", "branch", "agent-old")
        with self.assertRaises(SystemExit):
            nw.create("old", root=self.root, out=self.lines.append)
        self.assertFalse((self.tmp / "repo-old").exists())

    def test_names(self):
        self.assertEqual(nw.names("evalops", Path("C:/x/podcast-dev")),
                         (Path("C:/x/podcast-dev-evalops"), "agent-evalops", "podcast_test_evalops"))
        for bad in ("Service", "1a", "a-b", "", "a b"):
            with self.assertRaises(SystemExit):
                nw.names(bad, Path("C:/x/podcast-dev"))

    def test_settings_keeps_other_keys_and_refuses_other_db(self):
        folder = self.tmp / "wt"
        (folder / ".claude").mkdir(parents=True)
        p = folder / ".claude" / "settings.local.json"
        p.write_text(json.dumps({"permissions": {"allow": ["x"]}}), encoding="utf-8")
        nw.write_settings(folder, "podcast_test_demo")
        self.assertEqual(json.loads(p.read_text(encoding="utf-8")),
                         {"permissions": {"allow": ["x"]}, "env": {"PODCAST_TEST_DB": "podcast_test_demo"}})
        with self.assertRaises(SystemExit):
            nw.write_settings(folder, "podcast_test_other")


if __name__ == "__main__":
    unittest.main()
