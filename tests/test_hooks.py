"""하네스 훅 시험. 훅은 Claude Code 가 하는 그대로 JSON 을 표준 입력으로 받아 돌린다.

DB 도, 모델도 쓰지 않는다. 기록은 임시 파일(HARNESS_LOG)에 한다.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOKS = Path(os.environ.get("HARNESS_HOOKS_DIR") or ROOT / ".claude" / "hooks")   # 고칠 때 사본을 시험
sys.path.insert(0, str(HOOKS))
import guard  # noqa: E402
import harness_common as hc  # noqa: E402
import session_info  # noqa: E402
import stop_tests  # noqa: E402

PY = sys.executable


def run_hook(script, event, log_path):
    env = dict(os.environ, HARNESS_LOG=str(log_path), CLAUDE_PROJECT_DIR=str(ROOT), PYTHONIOENCODING="utf-8")
    data = event if isinstance(event, bytes) else json.dumps(event, ensure_ascii=False).encode("utf-8")
    r = subprocess.run([PY, str(HOOKS / script)], input=data, capture_output=True, env=env, timeout=60)
    out = r.stdout.decode("utf-8")
    return r.returncode, (json.loads(out) if out.strip() else None), r.stderr.decode("utf-8")


def shell(cmd, tool="Bash"):
    return {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"command": cmd}, "cwd": str(ROOT)}


def file_tool(tool, path, key="file_path"):
    return {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {key: path}, "cwd": str(ROOT)}


class GuardProcessTests(unittest.TestCase):
    """실제 훅 실행(하위 프로세스) 그대로: 막으면 deny JSON + 기록 한 줄."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "harness.log"

    def tearDown(self):
        self.tmp.cleanup()

    def test_deny_output_and_log(self):
        rc, out, _ = run_hook("guard.py", shell("cat .env"), self.log)
        self.assertEqual(rc, 0)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("[하네스]", out["systemMessage"])
        line = self.log.read_text(encoding="utf-8").strip()
        self.assertRegex(line, r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d \| 막음 \| 비밀파일 \| Bash \| ")

    def test_allow_prints_nothing(self):
        rc, out, _ = run_hook("guard.py", shell(".venv\\Scripts\\python -m unittest -v"), self.log)
        self.assertEqual((rc, out), (0, None))
        self.assertFalse(self.log.exists())

    def test_db_message_says_jinwoo(self):
        rc, out, _ = run_hook("guard.py", shell(
            'docker exec -i podcast-dev-db psql -U podcast -d podcast -c "ALTER TABLE mix.x ADD y int"'), self.log)
        self.assertIn("진우가 직접 실행", out["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertIn("| DB구조 |", self.log.read_text(encoding="utf-8"))

    def test_broken_input_fails_closed(self):
        rc, out, err = run_hook("guard.py", b"{not json", self.log)
        self.assertEqual(rc, 2)
        self.assertIn("막음", err)

    def guard_command(self):
        s = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
        return next(c["command"] for h in s["hooks"]["PreToolUse"] for c in h["hooks"] if "guard.py" in c["command"])

    def test_crash_exit_1_becomes_2(self):
        """guard.py 가 문법·import 오류로 못 뜨면 python 은 1 로 끝난다(Claude Code 는 1 이면 그냥 실행).
        settings.json 명령 끝의 '|| exit 2' 가 2(막음)로 바꾼다."""
        cmd = self.guard_command()
        self.assertTrue(cmd.rstrip().endswith("|| exit 2"), cmd)
        bash = next((b for b in (os.environ.get("CLAUDE_CODE_GIT_BASH_PATH"), "C:/Program Files/Git/bin/bash.exe",
                                 "/bin/bash") if b and Path(b).exists()), None)
        if not bash:
            self.skipTest("bash 없음")
        proj = Path(self.tmp.name) / "proj"
        hooks = proj / ".claude" / "hooks"
        hooks.mkdir(parents=True)
        for f in HOOKS.glob("*.py"):
            (hooks / f.name).write_bytes(f.read_bytes())
        cmd = cmd.replace('"$CLAUDE_PROJECT_DIR/.venv/Scripts/python.exe"', f'"{Path(PY).as_posix()}"')
        env = dict(os.environ, CLAUDE_PROJECT_DIR=proj.as_posix(), HARNESS_LOG=str(self.log),
                   PYTHONIOENCODING="utf-8")
        event = json.dumps(shell("cat .env")).encode("utf-8")
        r = subprocess.run([bash, "-c", cmd], input=event, capture_output=True, env=env, timeout=60)
        self.assertEqual(r.returncode, 0)                                     # 멀쩡하면 0 + deny JSON
        self.assertIn("deny", r.stdout.decode("utf-8"))
        guard_py = hooks / "guard.py"
        good = guard_py.read_text(encoding="utf-8")
        for broken in (good + "\ndef (\n", good.replace("import harness_common as hc", "import no_such_mod as hc")):
            guard_py.write_text(broken, encoding="utf-8")
            alone = subprocess.run([PY, str(guard_py)], input=event, capture_output=True, env=env, timeout=60)
            self.assertEqual(alone.returncode, 1)                             # 고치기 전: 1 → 도구가 실행됨
            r = subprocess.run([bash, "-c", cmd], input=event, capture_output=True, env=env, timeout=60)
            self.assertEqual(r.returncode, 2)                                 # 고친 뒤: 2 → 막음

    def test_password_never_logged(self):
        run_hook("guard.py", shell('PGPASSWORD=hunter2 psql -h 127.0.0.1 -d podcast -c "drop table mix.x"'), self.log)
        run_hook("guard.py", shell('psql "postgresql://podcast:s3cr3t@127.0.0.1:5435/podcast" -c "truncate mix.x"'),
                 self.log)
        run_hook("guard.py", shell('$env:PGPASSWORD = "pw999"; psql -d podcast -c "create table t(a int)"',
                                   "PowerShell"), self.log)
        text = self.log.read_text(encoding="utf-8")
        self.assertEqual(text.count("\n"), 3)
        for secret in ("hunter2", "s3cr3t", "pw999"):
            self.assertNotIn(secret, text)


class SecretTests(unittest.TestCase):
    BLOCK_SHELL = [
        ("Bash", "cat .env"),
        ("Bash", "cat ./reader.env | head"),
        ("Bash", "head -c 100 .env.local"),
        ("Bash", "cp .env /tmp/x && cat /tmp/x"),
        ("Bash", "python -c \"print(open('reader.env').read())\""),
        ("Bash", "cat .en?"),
        ("Bash", "cat *.env"),
        ("Bash", "cat $APPDATA/postgresql/pgpass.conf"),
        ("Bash", "grep -r podcast ~/AppData/Roaming/postgresql/"),
        ("PowerShell", "Get-Content .env"),
        ("PowerShell", "type reader.env"),
        ("PowerShell", "gc $env:APPDATA\\postgresql\\pgpass.conf"),
        ("PowerShell", "Select-String -Path .\\.env -Pattern PASS"),
        ("PowerShell", "Get-Content \"$env:APPDATA\\postgresql\\*\""),
        ("Bash", "cat secrets/db_passwords"),
        ("Bash", "head ./secrets/anthropic.env"),
        ("Bash", "ls secrets"),
        ("Bash", "docker exec podcast-dev-service cat /run/secrets/db_passwords"),
        ("PowerShell", "Get-Content .\\secrets\\db_passwords"),
    ]
    BLOCK_FILE = [
        ("Read", "file_path", "C:\\Users\\PC\\podcast-dev-harness\\.env"),
        ("Read", "file_path", "C:/Users/PC/podcast-dev/reader.env"),
        ("Read", "file_path", "C:\\Users\\PC\\AppData\\Roaming\\postgresql\\pgpass.conf"),
        ("Edit", "file_path", "C:\\Users\\PC\\podcast-dev-harness\\.env"),
        ("Write", "file_path", "reader.env"),
        ("Grep", "path", ".env"),
        ("Grep", "glob", "*.env"),
        ("Grep", "path", "C:\\Users\\PC\\AppData\\Roaming\\postgresql"),
        ("Read", "file_path", "C:\\Users\\PC\\podcast-dev\\secrets\\db_passwords"),
        ("Read", "file_path", "C:/Users/PC/podcast-dev/secrets/anthropic.env"),
        ("Edit", "file_path", "secrets/db_passwords"),
        ("Write", "file_path", "C:\\Users\\PC\\podcast-dev\\secrets\\new_key"),
        ("Grep", "path", "C:\\Users\\PC\\podcast-dev\\secrets"),
    ]
    ALLOW = [
        ("Bash", "ls .venv/Scripts"),
        ("Bash", "python -c \"import os; print(os.environ.get('PODCAST_TEST_DB'))\""),
        ("PowerShell", "echo $env:PODCAST_TEST_DB"),
        ("Bash", "cat sync.conf.example"),
        ("Bash", "git status"),
        ("Bash", "grep -n secrets: compose.yaml"),          # compose 의 secrets: 열쇠 이름은 파일이 아니다
        ("Bash", "python -m unittest tests.test_secrets_x"),
    ]

    def test_block_shell(self):
        for tool, cmd in self.BLOCK_SHELL:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(guard.check_secret(tool, {"command": cmd}))

    def test_block_file_tools(self):
        for tool, key, path in self.BLOCK_FILE:
            with self.subTest(tool=tool, path=path):
                self.assertIsNotNone(guard.check_secret(tool, {key: path}))

    def test_allow(self):
        for tool, cmd in self.ALLOW:
            with self.subTest(cmd=cmd):
                self.assertIsNone(guard.check_secret(tool, {"command": cmd}))
        self.assertIsNone(guard.check_secret("Read", {"file_path": str(ROOT / ".venv" / "pyvenv.cfg")}))
        self.assertIsNone(guard.check_secret("Read", {"file_path": str(ROOT / "mixdb.py")}))


class DbTests(unittest.TestCase):
    D = "docker exec -i podcast-dev-db "
    BLOCK = [
        D + 'psql -U podcast -d podcast -c "ALTER TABLE mix.x ADD y int"',
        D + 'psql -U podcast -c "drop table mix.x"',                      # -d 없음 = podcast
        D + 'psql -U podcast --dbname=podcast -c "TRUNCATE mix.eval_runs"',
        D + 'psql -U podcast -d postgres -c "drop database podcast"',
        D + "dropdb -U podcast podcast",
        D + "pg_restore -U podcast -d podcast --clean /dump/x.dump",
        'echo "create index i on mix.x(a)" | ' + D + "psql -U podcast -d podcast",
        'psql -h 127.0.0.1 -p 5435 "dbname=podcast user=podcast" -c "create table t(a int)"',
        "python -c \"import mixdb; mixdb.connect().execute('create table mix.t(a int)')\"",
        ".venv\\Scripts\\python -c \"import mixdb; c=mixdb.connect('podcast'); c.execute('drop table mix.t')\"",
        ".venv\\Scripts\\python migrate_question_no.py",
        ".venv/Scripts/python.exe migrate_filter_version.py --db podcast",
        "py migrate_question_no.py",
        "python -c \"import migrate_question_no as m; m.main(['--db', 'podcast'])\"",
    ]
    ALLOW = [
        D + 'psql -U podcast -d podcast_test_harness -c "create table t(a int)"',
        D + 'psql -U podcast -d podcast -c "select count(*) from mix.eval_runs"',
        D + 'psql -U podcast -d postgres -c "create database podcast_test_harness owner podcast"',
        D + "dropdb -U podcast podcast_test_harness",
        ".venv\\Scripts\\python migrate_question_no.py --db podcast_test_harness",
        ".venv\\Scripts\\python -m unittest -v",
        ".venv\\Scripts\\python embed_all.py --db podcast",
        'grep -n "create table" mixdb.py',
        "cat migrate_question_no.py",
        "git add migrate_question_no.py",
        'git commit -m "psql 로 drop table 을 막는 훅"',
        "git commit -F - <<'EOF'\npython 으로 create table 막기\nEOF",
        "docker compose ps",
    ]

    def test_block(self):
        for cmd in self.BLOCK:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(guard.check_db(cmd))

    def test_allow(self):
        for cmd in self.ALLOW:
            with self.subTest(cmd=cmd):
                self.assertIsNone(guard.check_db(cmd))

    def test_sql_file_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "x.sql").write_text("ALTER TABLE mix.x ADD y int;\n", encoding="utf-8")
            Path(tmp, "y.sql").write_text("select 1;\n", encoding="utf-8")
            self.assertIsNotNone(guard.check_db(self.D + "psql -U podcast -d podcast -f x.sql", tmp))
            self.assertIsNotNone(guard.check_db(self.D + "psql -U podcast -d podcast < x.sql", tmp))
            self.assertIsNone(guard.check_db(self.D + "psql -U podcast -d podcast -f y.sql", tmp))


class OtherTests(unittest.TestCase):
    def test_ssh_and_down_v(self):
        for cmd in ("ssh jinnu@server.example 'docker ps'", "scp a b:/tmp", "cd x; ssh.exe host",
                    "docker compose down -v", "docker-compose down --volumes"):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(guard.check_other(cmd)[1])
        for cmd in ("docker compose down", 'git commit -m "ssh 막기"', "ls ~/.ssh_config_backup",
                    "grep -n ssh sync_from_server.py"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(guard.check_other(cmd)[1])

    def test_powershell_ssh_is_denied_by_hook(self):
        out = guard.decide(shell("ssh jinnu@host 'sudo docker ps'", "PowerShell"))
        self.assertEqual(out[0], "서버")


PY_EDIT = (".venv/Scripts/python - <<'EOF'\n"
           "from pathlib import Path\n"
           "p = Path('grounding.py')\n"
           "s = p.read_text(encoding='utf-8')\n"
           "s = s.replace('x', '판정 표는 migrate_grounding.py 로 만든다. create table mix.t (a int); "
           "alter table mix.t add b int')\n"
           "p.write_text(s, encoding='utf-8')\n"
           "EOF\n"
           "git diff --stat")


class GuardCaseTests(unittest.TestCase):
    """12/15 오후 사례: 글자가 '여는 파일'·'실행하는 것' 자리에 있을 때만 막는다. 판단이 안 되면 막는다.
    (tool, 명령). 고치기 전 결과는 out\\claude_report_1215_pm.md 에 적었다."""

    PASS = [
        ("Bash", 'grep -n "\\.env\\|secrets/" .gitignore'),
        ("Bash", "grep -n 'migrate_' service_answers.py"),
        ("Bash", 'grep -rn "migrate_\\|reader.env" --include=*.py tests'),
        ("Bash", 'git grep -n "secrets/\\|\\.env"'),
        ("PowerShell", "Select-String -Pattern '\\.env|secrets/' -Path compose.yaml"),
        ("PowerShell", "Select-String 'migrate_' grounding.py"),
        ("Bash", "printf 'secrets/\\n' >> .gitignore"),
        ("Bash", 'git commit -m ".env 와 secrets/ 를 읽지 않게 가드 고침"'),
        ("Bash", "git commit -q -F - <<'EOF'\nreader.env 와 secrets/ 는 막는다\n\nCo-Authored-By: x\nEOF"),
        ("Bash", "git commit -m \"$(cat <<'EOF'\n.env 정리\nEOF\n)\""),
        ("Bash", PY_EDIT),
        ("Bash", ".venv\\Scripts\\python -c \"import anthropic, inspect; "
                 "print(inspect.signature(anthropic.Anthropic().messages.create))\""),
        ("Bash", "git grep -n KEY"),
        ("Bash", "docker compose config --quiet"),
    ]
    BLOCK = [
        ("Bash", "grep -rn KEY ."),
        ("Bash", "grep -r ANTHROPIC"),
        ("Bash", "find . -type f -exec cat {} +"),
        ("Bash", "find . -name '*.conf' -exec head -5 {} \\;"),
        ("PowerShell", "Get-ChildItem -Recurse -File | Get-Content"),
        ("PowerShell", "gci -Force | Select-String KEY"),
        ("Bash", "git ls-files -o -i --exclude-standard | xargs cat"),
        ("Bash", "cat $(git ls-files -o -i --exclude-standard)"),
        ("Bash", "docker inspect podcast-dev-service"),
        ("Bash", "docker exec podcast-dev-service env"),
        ("Bash", "docker exec -it podcast-dev-service printenv ANTHROPIC_API_KEY"),
        ("Bash", "docker compose exec service printenv"),
        ("Bash", "docker compose config"),
        ("Bash", "docker volume rm podcast-dev_pgdata"),
        ("Bash", "docker system prune -a --volumes"),
        ("Bash", "grep KEY .env"),
        ("PowerShell", "Select-String -Pattern KEY -Path .env"),
        ("Bash", "echo x > .env"),
        ("Bash", "python -c \"print(open('.env').read())\""),
        ("Bash", ".venv/Scripts/python - <<'EOF'\nfrom pathlib import Path\nprint(Path('.env').read_text())\nEOF"),
        ("Bash", ".venv/Scripts/python - <<'EOF'\nimport mixdb\nmixdb.connect().execute('create table mix.t (a int)')\nEOF"),
        ("Bash", ".venv/Scripts/python - <<'EOF'\nimport migrate_grounding\nmigrate_grounding.main([])\nEOF"),
    ]

    # 위 사례 말고 고치면서 정한 것
    MORE_PASS = [
        ("Bash", "git commit -m \"$(cat <<'EOF'\nuser's .env fix (done)\nEOF\n)\""),   # 홑따옴표·괄호가 든 글
        ("Bash", "grep -rn KEY tests"),                       # 비밀 파일이 없는 폴더
        ("Bash", "rg -n KEY"),                                # rg 는 .gitignore 를 따른다(.env, secrets/ 무시)
        ("Bash", "docker inspect -f '{{.State.Health.Status}}' podcast-dev-db"),
        ("Bash", "docker exec podcast-dev-db psql -U podcast -d podcast -c 'select 1'"),
        ("Bash", "find . -name '*.py' -exec ls -l {} +"),
        ("Bash", "git ls-files | xargs echo"),
        ("Bash", "cp out/a.md ."),
        ("Bash", "cat tests/*.py | wc -l"),
        ("PowerShell", "Get-ChildItem -Recurse -Filter *.py | Measure-Object"),
        ("Bash", "echo '.env' | grep -c env"),
        ("PowerShell", "@'\nfrom pathlib import Path\nPath('a.txt').write_text('create table x')\n'@ | "
                       ".venv\\Scripts\\python -"),
    ]
    MORE_BLOCK = [
        ("Bash", "cat \".env"),                               # 따옴표가 안 닫힘 → 글자 검사
        ("Bash", "docker inspect \"podcast-dev-service"),      # 쪼개지 못해도 docker 꼴은 막음
        ("Bash", "sh -c 'docker exec podcast-dev-service env'"),
        ("Bash", "docker exec podcast-dev-service sh -c 'echo $ANTHROPIC_API_KEY'"),
        ("Bash", "docker exec podcast-dev-service cat /proc/1/environ"),
        ("PowerShell", "powershell -EncodedCommand ZQBjAGgAbwA="),
        ("Bash", "echo .env | xargs cat"),
        ("Bash", "cat <<'EOF' > .env\nx\nEOF"),
        ("Bash", "while read f; do cat \"$f\"; done < list.txt"),
        ("Bash", "for f in *; do head -1 $f; done"),
        ("PowerShell", "Get-ChildItem | ForEach-Object { Get-Content $_.FullName }"),
        ("Bash", "cat .*"),
        ("Bash", "cp -r . /tmp/copy"),
        ("Bash", "tar czf /tmp/x.tgz ."),
        ("Bash", "cat '.e'\"nv\""),
        ("Bash", "rg --hidden --no-ignore KEY"),
        ("Bash", "grep -rn KEY --include=*.env ."),
        ("Bash", "printf 'x' | python -c \"import sys; open('.env','w').write(sys.stdin.read())\""),
        ("Bash", "echo 'import mixdb; mixdb.connect().execute(\"drop table mix.x\")' | python -"),
        ("Bash", "docker compose -f compose.yaml config"),
        ("Bash", "docker volume prune -f"),
        ("Bash", "git commit -m \"$(cat .env)\""),             # 커밋 글 속 $(...) 는 실행된다
    ]

    def test_pass(self):
        for tool, cmd in self.PASS + self.MORE_PASS:
            with self.subTest(cmd=cmd):
                self.assertIsNone(guard.decide(shell(cmd, tool)))

    def test_block(self):
        for tool, cmd in self.BLOCK + self.MORE_BLOCK:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(guard.decide(shell(cmd, tool)))

    def test_same_verdict_in_clean_clone(self):
        """와일드카드 판정은 폴더에 지금 비밀 파일이 있는지와 상관없이 같다(깨끗한 clone 에서 'cat .*' 가 통과했었다).
        점 무늬나 비밀 이름 조각이 든 무늬는 비밀 이름에 맞을 수 있으면 막는다. 폴더 통째 읽기는 따로(작업 폴더는 늘 막음)."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        Path(tmp, "a.py").write_text("x", encoding="utf-8")
        here = lambda cmd: {**shell(cmd), "cwd": tmp}
        for cmd in ("cat .*", "head -1 .e*", "cat *.env", "type *pass*", "cat ./.??*"):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(guard.decide(here(cmd)))
        for cmd in ("ls *", "cat *.py", "wc -l *", "head -3 *.py"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(guard.decide(here(cmd)))

    def test_block_kind(self):
        self.assertEqual(guard.decide(shell("docker volume rm podcast-dev_pgdata"))[0], "DB구조")
        self.assertEqual(guard.decide(shell("docker exec podcast-dev-service env"))[0], "비밀파일")
        self.assertEqual(guard.decide(shell("grep -rn KEY ."))[0], "비밀파일")

    def test_limits_are_written(self):
        """글자 쪼개기·임시 스크립트는 못 막는다는 것을 guard.py 머리와 CLAUDE.md 에 적어 둔다."""
        for text in (guard.__doc__, (ROOT / "CLAUDE.md").read_text(encoding="utf-8")):
            self.assertIn("글자 쪼개기", text)
            self.assertIn("임시 스크립트", text)


class StopTests(unittest.TestCase):
    """stop_tests.main 을 시험 실행·지문만 바꿔 끼워 돌린다(진짜 시험을 다시 돌리면 끝없이 돈다)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.patches = {"LOG": t / "harness.log", "STATE": t / "state.json"}
        self.saved = {k: getattr(hc, k) for k in self.patches}
        for k, v in self.patches.items():
            setattr(hc, k, v)
        self.saved_fns = (stop_tests.run_tests, stop_tests.fingerprint, hc.read_input)
        self.fp = "tree1"
        stop_tests.fingerprint = lambda: self.fp
        hc.read_input = lambda: {"session_id": "s1", "hook_event_name": "Stop"}
        self.calls = 0

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(hc, k, v)
        stop_tests.run_tests, stop_tests.fingerprint, hc.read_input = self.saved_fns
        os.environ.pop("HARNESS_TESTS", None)
        self.tmp.cleanup()

    def fake(self, rc):
        def run(modules):
            self.calls += 1
            self.modules = modules
            body = "Ran 5 tests in 1.0s\n\nOK" if rc == 0 else "FAIL: test_x\nRan 5 tests in 1.0s\n\nFAILED (failures=1)"
            return rc, body, 1.0
        stop_tests.run_tests = run

    def stop(self):
        got = []
        saved, hc.emit = hc.emit, got.append
        try:
            rc = stop_tests.main()
        finally:
            hc.emit = saved
        self.assertEqual(rc, 0)
        return got[0] if got else None

    def log_lines(self):
        return self.patches["LOG"].read_text(encoding="utf-8").strip().splitlines()

    def test_fail_blocks_then_gives_up(self):
        self.fake(1)
        for i in range(1, stop_tests.MAX_BLOCKS + 1):
            out = self.stop()
            self.assertEqual(out["decision"], "block")
            self.assertIn("FAILED", out["reason"])
            self.assertIn(f"{i}/{stop_tests.MAX_BLOCKS}", out["reason"])
        out = self.stop()
        self.assertNotIn("decision", out)
        self.assertIn("완료 아님", out["systemMessage"])
        self.assertIn("실패·멈춤허용", self.log_lines()[-1])

    def test_pass_then_skip_until_change(self):
        self.fake(0)
        out = self.stop()
        self.assertIn("시험 통과(fast)", out["systemMessage"])
        self.assertEqual(self.modules, stop_tests.FAST_TESTS)
        self.stop()
        self.assertEqual(self.calls, 1)              # 바뀐 것 없으니 다시 안 돌림
        self.assertIn("| 생략 |", self.log_lines()[-1])
        self.fp = "tree2"
        self.stop()
        self.assertEqual(self.calls, 2)

    def test_full_suite_option(self):
        os.environ["HARNESS_TESTS"] = "full"
        self.fake(0)
        self.stop()
        self.assertEqual(self.modules, [])           # 인자 없는 unittest = 전체
        self.assertIn("| 통과 | full |", self.log_lines()[-1])

    def test_pass_resets_block_count(self):
        self.fake(1)
        self.stop()
        self.fake(0)
        self.stop()
        self.assertEqual(hc.load_state()["blocks"], {})

    def test_stop_uses_own_test_db(self):
        self.assertEqual(stop_tests.stop_test_db({}), "podcast_test_stop")
        self.assertEqual(stop_tests.stop_test_db({"PODCAST_TEST_DB": "podcast_test"}), "podcast_test_stop")
        self.assertEqual(stop_tests.stop_test_db({"PODCAST_TEST_DB": "podcast_test_full"}), "podcast_test_full_stop")
        self.assertEqual(stop_tests.stop_test_db({"PODCAST_TEST_DB": "podcast_test_stop"}), "podcast_test_stop")
        import re
        for name in ("podcast_test_stop", "podcast_test_mcp_stop"):              # pgtest 가 받는 이름
            self.assertRegex(name, r"^podcast_test(_[a-z0-9_]+)?$")

    def test_lock_busy_is_not_code_failure(self):
        from tests import dblock
        self.assertEqual(stop_tests.LOCK_MARK, dblock.MARK)
        who = (f"{dblock.MARK} 시험 DB podcast_test_stop 를 C:\\x\\podcast-dev (pid 1, 2026-12-14 15:00:00 시작) 이 "
               "쓰고 있음. 600초 기다렸지만 안 끝나 멈춤 — DB 를 지우지 않았다")

        def run(modules):
            return 1, f"ERROR: setUpClass\ntests.dblock.LockBusy: {who}\nRan 3 tests in 600s\n\nFAILED (errors=1)", 600.0
        stop_tests.run_tests = run
        out = self.stop()
        self.assertEqual(out["decision"], "block")
        self.assertIn("코드 실패가 아니다", out["reason"])
        self.assertIn("C:\\x\\podcast-dev (pid 1, 2026-12-14 15:00:00 시작)", out["reason"])
        self.assertIn("잠금", out["systemMessage"])
        self.assertIn("| 시험 | 잠금·막음 |", self.log_lines()[-1])

    def test_fast_suite_has_lock_tests(self):
        self.assertIn("tests.test_dblock", stop_tests.FAST_TESTS)

    def test_fingerprint_is_tree_hash(self):
        fp = self.saved_fns[1]()
        self.assertRegex(fp or "", r"^[0-9a-f]{40}$")


class SettingsTests(unittest.TestCase):
    """훅이 켜져 있고, 어느 settings 파일도 차단을 풀지 않는지."""

    SECRET_WORDS = (".env", "pgpass", "postgresql")

    def settings_files(self):
        folders = [ROOT] + [ROOT.parent / n for n in ("podcast-dev", "podcast-dev-mcp", "podcast-dev-harness")]
        files = {f / ".claude" / name for f in folders for name in ("settings.json", "settings.local.json")}
        files.add(Path.home() / ".claude" / "settings.json")
        files.add(Path.home() / ".claude" / "settings.local.json")
        return sorted(p for p in files if p.exists())

    def test_hooks_registered(self):
        s = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
        pre = s["hooks"]["PreToolUse"]
        matchers = " ".join(h["matcher"] for h in pre)
        for tool in ("Bash", "PowerShell", "Read", "Grep", "Edit", "Write"):
            self.assertIn(tool, matchers)
        self.assertTrue(any("guard.py" in c["command"] for h in pre for c in h["hooks"]))
        self.assertTrue(any("stop_tests.py" in c["command"] for h in s["hooks"]["Stop"] for c in h["hooks"]))
        self.assertTrue(any("session_info.py" in c["command"]
                            for h in s["hooks"]["SessionStart"] for c in h["hooks"]))
        deny = " ".join(s["permissions"]["deny"])
        for word in (".env", "reader.env", "pgpass.conf"):
            self.assertIn(word, deny)

    def test_no_settings_file_undoes_blocks(self):
        for path in self.settings_files():
            with self.subTest(path=str(path)):
                s = json.loads(path.read_text(encoding="utf-8"))
                self.assertFalse(s.get("disableAllHooks"), "훅을 끄는 설정")
                allow = " ".join((s.get("permissions") or {}).get("allow") or []).lower()
                for word in self.SECRET_WORDS:
                    self.assertNotIn(word, allow, "비밀 파일을 허용하는 규칙")
                self.assertNotIn("Bash(ssh", allow)
                if path.name == "settings.local.json":
                    self.assertNotIn("hooks", s, "local 설정이 훅을 바꿈")

    def test_log_is_not_committed(self):
        r = subprocess.run(["git", "check-ignore", ".claude/harness.log", ".claude/hooks/state.json"],
                           cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(len(r.stdout.split()), 2)


class OutsideTests(unittest.TestCase):
    """작업 폴더(CLAUDE_PROJECT_DIR) 밖 고치기를 막는지. 실제 훅 실행 그대로."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "harness.log"

    def tearDown(self):
        self.tmp.cleanup()

    def hook(self, tool, path, key="file_path"):
        rc, out, err = run_hook("guard.py", file_tool(tool, str(path), key), self.log)
        self.assertEqual(rc, 0, err)
        return out

    def test_block_other_worktrees(self):
        cases = [
            ("Write", ROOT.parent / "podcast-dev-mcp" / "mcp_server" / "x.py"),
            ("Edit", ROOT.parent / "podcast-dev-harness" / "CLAUDE.md"),
            ("MultiEdit", str(ROOT.parent / "podcast-dev-mcp" / "a.py").upper()),
            ("Edit", ROOT / "tests" / ".." / ".." / "podcast-dev-mcp" / "search.py"),   # .. 로 빠져나가기
            ("Edit", "..\\podcast-dev-harness\\.claude\\hooks\\guard.py"),          # 상대 경로
            ("Write", "C:/Users/PC/other/file.txt"),
        ]
        if ROOT.name != "podcast-dev":
            cases.append(("Edit", ROOT.parent / "podcast-dev" / "search.py"))         # worktree 에서 원래 폴더
        for tool, path in cases:
            with self.subTest(tool=tool, path=str(path)):
                out = self.hook(tool, path)
                self.assertIsNotNone(out, "막아야 함")
                self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
                self.assertIn("작업 폴더", out["hookSpecificOutput"]["permissionDecisionReason"])
        out = self.hook("NotebookEdit", ROOT.parent / "podcast-dev-mcp" / "n.ipynb", key="notebook_path")
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("| 막음 | 폴더밖 | Write |", self.log.read_text(encoding="utf-8"))

    def test_same_prefix_folder_is_outside(self):
        # C:\...\podcast-dev-mcp 는 C:\...\podcast-dev 로 시작하지만 안쪽이 아니다
        out = self.hook("Write", str(ROOT) + "-mcp\\x.py")
        self.assertIsNotNone(out)

    def test_allow_inside_and_scratch(self):
        cases = [
            ("Write", ROOT / "tests" / "new_file.py"),
            ("Edit", str(ROOT / "search.py").upper()),          # 대소문자만 다름
            ("Edit", str(ROOT / "search.py").replace("\\", "/")),
            ("Write", "tests/x.py"),                             # 상대 경로(cwd = ROOT)
            ("Write", Path(tempfile.gettempdir()) / "claude" / "scratch" / "a.py"),
            ("Write", Path.home() / ".claude" / "projects" / "x" / "memory" / "m.md"),
            ("Read", ROOT.parent / "podcast-dev-mcp" / "search.py"),    # 읽기는 막지 않는다
            ("Grep", ROOT.parent / "podcast-dev-mcp"),
        ]
        for tool, path in cases:
            with self.subTest(tool=tool, path=str(path)):
                key = "path" if tool == "Grep" else "file_path"
                self.assertIsNone(self.hook(tool, path, key))
        self.assertFalse(self.log.exists())


class SessionInfoTests(unittest.TestCase):
    """창 열 때 폴더·브랜치·역할·시험 DB 한 줄과 경고."""

    ROLES = session_info.parse_roles((ROOT / "PARALLEL.md").read_text(encoding="utf-8"))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "harness.log"

    def tearDown(self):
        self.tmp.cleanup()

    def test_roles_from_parallel_md(self):
        by_folder = {r["folder"]: r for r in self.ROLES}
        self.assertEqual(by_folder["podcast-dev"]["branch"], "main")
        self.assertEqual(by_folder["podcast-dev"]["db"], "podcast_test")
        self.assertEqual((by_folder["podcast-dev-mcp"]["branch"], by_folder["podcast-dev-mcp"]["db"]),
                         ("agent-mcp", "podcast_test_mcp"))
        self.assertEqual((by_folder["podcast-dev-harness"]["branch"], by_folder["podcast-dev-harness"]["db"]),
                         ("agent-harness", "podcast_test_harness"))
        self.assertEqual(by_folder["podcast-dev-harness"]["job"], "하네스 보강")

    def test_roles_second_round(self):
        """2회차 표도 읽고, 1회차 표를 덮어쓰지 않는다."""
        by_folder = {r["folder"]: r for r in self.ROLES}
        self.assertEqual((by_folder["podcast-dev-service"]["branch"], by_folder["podcast-dev-service"]["db"]),
                         ("agent-service", "podcast_test_service"))
        self.assertEqual((by_folder["podcast-dev-evalops"]["branch"], by_folder["podcast-dev-evalops"]["db"]),
                         ("agent-evalops", "podcast_test_evalops"))
        self.assertEqual(by_folder["podcast-dev-mcp"]["branch"], "agent-mcp")
        role, db, warns = self.check("podcast-dev-service", "agent-service", local_db="podcast_test_service")
        self.assertEqual((db, warns), ("podcast_test_service", []))
        self.assertIn("에이전트 A", role)
        _, _, w = self.check("podcast-dev-service", "agent-evalops", local_db="podcast_test_service")
        self.assertTrue(any("다른 사람 자리" in x for x in w), w)

    def check(self, folder, branch, env_db=None, local_db=None, worktree=True):
        return session_info.check(Path("C:/Users/PC") / folder, branch, env_db, local_db, self.ROLES, worktree)

    def test_right_places_have_no_warning(self):
        self.assertEqual(self.check("podcast-dev", "main", worktree=False)[2], [])
        role, db, warns = self.check("podcast-dev-mcp", "agent-mcp", local_db="podcast_test_mcp")
        self.assertEqual((db, warns), ("podcast_test_mcp", []))
        self.assertIn("에이전트 1", role)
        role, db, warns = self.check("podcast-dev-harness", "agent-harness", "podcast_test_harness",
                                     "podcast_test_harness")
        self.assertEqual(warns, [])
        self.assertIn("하네스", role)

    def test_wrong_places_warn(self):
        _, _, w = self.check("podcast-dev-mcp", "agent-harness", local_db="podcast_test_mcp")
        self.assertTrue(any("다른 사람 자리" in x for x in w), w)
        _, _, w = self.check("podcast-dev-mcp", "agent-mcp", local_db="podcast_test_harness")
        self.assertTrue(any("podcast_test_mcp" in x for x in w), w)
        _, _, w = self.check("podcast-dev-mcp", "agent-mcp", env_db="podcast_test_harness",
                             local_db="podcast_test_mcp")
        self.assertTrue(any("둘이다" in x for x in w), w)
        role, db, w = self.check("podcast-dev-wrong", "demo-wrong")
        self.assertEqual((role, db), ("모름", None))
        self.assertEqual(len(w), 3, w)     # 폴더 모름, 브랜치 모름, 시험 DB 없음
        _, _, w = self.check("podcast-dev", "agent-mcp", worktree=False)
        self.assertTrue(any("다른 사람 자리" in x for x in w), w)

    def run_session(self, project_dir, extra_env=None):
        env = dict(os.environ, HARNESS_LOG=str(self.log), CLAUDE_PROJECT_DIR=str(project_dir),
                   PYTHONIOENCODING="utf-8", PODCAST_TEST_DB="", **(extra_env or {}))
        event = json.dumps({"hook_event_name": "SessionStart", "source": "startup", "cwd": str(project_dir)})
        r = subprocess.run([PY, str(HOOKS / "session_info.py")], input=event.encode("utf-8"), capture_output=True,
                           env=env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8"))
        return json.loads(r.stdout.decode("utf-8"))

    def test_hook_one_line_here(self):
        out = self.run_session(ROOT)
        msg = out["systemMessage"]
        self.assertTrue(msg.startswith(f"[하네스] 폴더 {ROOT} | 브랜치 "), msg)
        self.assertIn("| 역할 ", msg)
        self.assertIn("| 시험 DB ", msg)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn("| 창 | startup |", self.log.read_text(encoding="utf-8"))

    def test_hook_warns_big_in_wrong_folder(self):
        wrong = Path(self.tmp.name) / "podcast-dev-wrong"
        wrong.mkdir()
        (wrong / "PARALLEL.md").write_text((ROOT / "PARALLEL.md").read_text(encoding="utf-8"), encoding="utf-8")
        (wrong / ".git").write_text("gitdir: nowhere\n", encoding="utf-8")   # worktree 꼴
        out = self.run_session(wrong)
        msg = out["systemMessage"]
        self.assertIn("!!! 경고", msg)
        self.assertIn("PARALLEL.md 에 없는 폴더", msg)
        self.assertIn("시험 DB 가 정해지지 않았다", msg)
        self.assertIn("!!! 경고", out["hookSpecificOutput"]["additionalContext"])   # Claude 도 본다
        log = self.log.read_text(encoding="utf-8")
        self.assertIn("| 경고 | 창 |", log)


if __name__ == "__main__":
    unittest.main()
