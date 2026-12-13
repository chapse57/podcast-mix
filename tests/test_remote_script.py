"""remote/devcopy_dump.sh 시험. Git Bash 에서 가짜 sudo·docker 로 돌린다 (실제 서버 안 씀)."""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import sync_from_server as s  # noqa: E402

SCRIPT = ROOT / "remote" / "devcopy_dump.sh"


def find_git_bash():
    # PATH 의 bash 는 WSL 일 수 있어서 Git Bash 를 직접 찾는다
    for p in (os.environ.get("GIT_BASH"), r"C:\Program Files\Git\bin\bash.exe",
              r"C:\Program Files\Git\usr\bin\bash.exe"):
        if p and Path(p).exists():
            return p
    git = shutil.which("git")
    if git:
        cand = Path(git).resolve().parent.parent / "bin" / "bash.exe"
        if cand.exists():
            return str(cand)
    raise RuntimeError("Git Bash 를 못 찾음 (GIT_BASH 환경 변수로 지정)")


FAKE_SUDO = """#!/usr/bin/env bash
# 가짜 sudo: -v(비밀번호 확인)는 기록만, 나머지는 그대로 실행
if [ "$1" = -v ]; then echo v >> "$FAKE/sudo_v.log"; exit 0; fi
exec "$@"
"""

FAKE_DOCKER = """#!/usr/bin/env bash
# 가짜 docker: "compose -f F exec -T db <명령...>" 만 흉내 낸다
while [ $# -gt 0 ] && [ "$1" != db ]; do shift; done
shift
echo "$1" >> "$FAKE/calls.log"
case "$1" in
  psql)
    n=$(( $(cat "$FAKE/psql_n" 2>/dev/null || echo 0) + 1 ))
    echo "$n" > "$FAKE/psql_n"
    cat "$FAKE/counts$n.txt" ;;
  pg_dump) cat "$FAKE/fake.dump" ;;
  pg_restore) cat > /dev/null; exit "$(cat "$FAKE/list_rc")" ;;
  *) echo "unexpected: $*" >&2; exit 99 ;;
esac
"""

OLD_DUMPS = [f"podcast-2020010{i}T000000Z.dump" for i in range(1, 5)]  # 오래된 덤프 4개


class RemoteScriptTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.bash = find_git_bash()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home, self.bin, self.fake = self.tmp / "home", self.tmp / "bin", self.tmp / "fake"
        for d in (self.home / "devcopy", self.bin, self.fake):
            d.mkdir(parents=True)
        self.write(self.bin / "sudo", FAKE_SUDO)
        self.write(self.bin / "docker", FAKE_DOCKER)
        # 바이너리 덤프 흉내: \r\n, NUL 이 섞여도 깨지지 않아야 함
        self.dump_bytes = b"PGDMP\x00\x01\r\n\x1a" + bytes(range(256)) * 10
        (self.fake / "fake.dump").write_bytes(self.dump_bytes)
        self.write(self.fake / "list_rc", "0\n")
        for name in OLD_DUMPS:
            (self.home / "devcopy" / name).write_bytes(b"old")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def write(path, text):
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def set_counts(self, before, after):
        self.write(self.fake / "counts1.txt", before)
        self.write(self.fake / "counts2.txt", after)

    def run_script(self):
        wrapper = ('export HOME="$(cygpath -u "$1")" PATH="$(cygpath -u "$2"):$PATH" FAKE="$(cygpath -u "$3")"; '
                   'script="$(cygpath -u "$4")"; shift 4; exec bash "$script" "$@"')
        r = subprocess.run(
            [self.bash, "-c", wrapper, "_", str(self.home), str(self.bin), str(self.fake), str(SCRIPT),
             "/home/jinnu/podcast/compose.yaml", "podcast", "podcast"],
            capture_output=True, text=True, encoding="utf-8")
        return r.returncode, r.stdout + r.stderr

    def dumps(self):
        return sorted(p.name for p in (self.home / "devcopy").iterdir())

    def test_normal(self):
        self.set_counts("episodes 7654\nshows 49\n", "episodes 7654\nshows 49\n")
        rc, out = self.run_script()
        self.assertEqual(rc, 0, out)
        r = s.parse_remote_output(out)  # PC 쪽 해석기로 그대로 읽힌다
        self.assertEqual(r.counts, {"episodes": 7654, "shows": 49})
        name = r.file.rsplit("/", 1)[-1]
        self.assertRegex(name, r"^podcast-\d{8}T\d{6}Z\.dump$")
        saved = self.home / "devcopy" / name
        self.assertEqual(saved.read_bytes(), self.dump_bytes)
        self.assertEqual(r.size, len(self.dump_bytes))
        self.assertEqual(r.md5, hashlib.md5(self.dump_bytes).hexdigest())
        # 최근 3개만: 새 덤프 + 오래된 것 중 최신 2개
        self.assertEqual(self.dumps(), sorted(OLD_DUMPS[-2:] + [name]))
        # 순서: 세기 → 덤프 → 목록 확인 → 다시 세기, sudo 비밀번호 확인은 한 번
        calls = (self.fake / "calls.log").read_text().split()
        self.assertEqual(calls, ["psql", "pg_dump", "pg_restore", "psql"])
        self.assertEqual((self.fake / "sudo_v.log").read_text().split(), ["v"])

    def test_counts_changed_during_dump(self):
        self.set_counts("episodes 7654\nshows 49\n", "episodes 7655\nshows 49\n")
        rc, out = self.run_script()
        self.assertNotEqual(rc, 0, out)
        self.assertIn("ERROR 덤프 전후 행 수가 다름", out)
        self.assertNotIn("FILE ", out)
        self.assertEqual(self.dumps(), sorted(OLD_DUMPS), "실패했는데 덤프가 남거나 옛 덤프가 지워짐")
        with self.assertRaisesRegex(s.SyncError, "덤프 전후 행 수가 다름"):
            s.parse_remote_output(out)

    def test_restore_list_fails(self):
        self.set_counts("episodes 7654\n", "episodes 7654\n")
        self.write(self.fake / "list_rc", "1\n")
        rc, out = self.run_script()
        self.assertNotEqual(rc, 0, out)
        self.assertIn("ERROR pg_restore --list 실패", out)
        self.assertNotIn("FILE ", out)
        self.assertEqual(self.dumps(), sorted(OLD_DUMPS))
        calls = (self.fake / "calls.log").read_text().split()
        self.assertEqual(calls, ["psql", "pg_dump", "pg_restore"])


if __name__ == "__main__":
    unittest.main()
