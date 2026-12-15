"""운영(compose.yaml, Dockerfile, .dockerignore) 시험. 컨테이너를 띄우지 않고 파일만 읽는다(worktree 규칙 5).

- 기존 db 의 container_name, 볼륨 pgdata, 포트, ./dump 연결은 그대로
- db healthcheck, service 는 db 가 healthy 일 때 시작, restart unless-stopped, /health 확인
- 서비스 DB 접속은 PGHOST=db, PGPORT=5432. 비밀번호·키 값은 파일에 없고 env_file·secret 으로만
- e5 모델은 .hf-cache 를 읽기 전용으로
- 이미지에 비밀번호 파일·큰 폴더가 들어가지 않는다
"""

import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


class ComposeTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / "compose.yaml").read_text(encoding="utf-8")
        cls.c = yaml.safe_load(cls.text)

    def test_db_unchanged(self):
        db = self.c["services"]["db"]
        self.assertEqual(db["container_name"], "podcast-dev-db")
        self.assertEqual(db["image"], "pgvector/pgvector:pg17")
        self.assertEqual(db["ports"], ["127.0.0.1:5435:5432"])
        self.assertEqual(db["volumes"], ["pgdata:/var/lib/postgresql/data", "./dump:/dump:ro"])
        self.assertEqual(db["env_file"], ".env")
        self.assertIn("pgdata", self.c["volumes"])
        self.assertIn("pg_isready", " ".join(db["healthcheck"]["test"]))
        self.assertEqual(db["restart"], "unless-stopped")                # PC·서버가 다시 켜지면 같이 뜬다

    def test_service(self):
        s = self.c["services"]["service"]
        self.assertEqual(s["build"], ".")
        self.assertEqual(s["depends_on"], {"db": {"condition": "service_healthy"}})
        self.assertEqual(s["restart"], "unless-stopped")
        self.assertIn("/health", " ".join(s["healthcheck"]["test"]))
        env = s["environment"]
        self.assertEqual((env["PGHOST"], env["PGPORT"]), ("db", "5432"))
        self.assertEqual(env["PGPASSWORD"], "")                      # 값은 없다. 비밀번호는 secret 파일로
        # ANTHROPIC_API_KEY 는 서비스 전용 파일(env_file)로만. DB용 .env 는 받지 않는다
        self.assertEqual(s["env_file"], "${SERVICE_KEY_FILE:-./secrets/anthropic.env}")
        self.assertIn("./.hf-cache:/app/.hf-cache:ro", s["volumes"])
        self.assertTrue(all(p.startswith("127.0.0.1:") for p in s["ports"]))   # 밖에서 못 들어오게
        self.assertEqual(s["secrets"], ["db_passwords"])
        self.assertIn("db_passwords", self.c["secrets"])
        self.assertNotEqual(s.get("container_name"), "podcast-dev-db")

    def test_db_gets_no_api_key_file(self):
        # db 는 DB용 .env 만. 서비스 키 파일은 받지 않는다
        db = self.c["services"]["db"]
        self.assertNotIn("anthropic", str(db.get("env_file")))
        self.assertNotIn("anthropic", str(db.get("environment", "")))

    def test_service_app_matches_a(self):
        # 2회차 A 의 FastAPI 앱 위치(service/app.py 의 app)와 같아야 한다
        s = self.c["services"]["service"]
        self.assertEqual(s["environment"]["SERVICE_APP"], "${SERVICE_APP:-service.app:app}")
        self.assertIn("SERVICE_APP=service.app:app", (ROOT / "Dockerfile").read_text(encoding="utf-8"))
        app_py = ROOT / "service" / "app.py"
        if app_py.exists():                                          # service/ 가 없어도 통과(약속)
            self.assertRegex(app_py.read_text(encoding="utf-8"), r"(?m)^app\s*=")

    def test_gitignore_secrets(self):
        lines = {x.strip() for x in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()}
        self.assertIn("secrets/", lines)
        attrs = (ROOT / ".gitattributes").read_text(encoding="utf-8")
        self.assertRegex(attrs, r"(?m)^Dockerfile\s+text\s+eol=lf\s*$")

    def test_no_secret_values(self):
        for name in ("compose.yaml", "Dockerfile"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotRegex(text, r"sk-ant-")
            self.assertNotRegex(text, r"(?im)^\s*(ANTHROPIC_API_KEY|POSTGRES_PASSWORD)\s*[:=]")
            for m in re.finditer(r"(?im)PGPASSWORD\s*[:=]\s*(\S*)", text):
                self.assertIn(m.group(1), ('""', "''"), name)

    def test_dockerfile(self):
        text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertRegex(text, r"(?m)^FROM python:3\.10")
        self.assertIn("pywin32", text)                               # Windows 전용 패키지는 뺀다
        self.assertIn("download.pytorch.org/whl/cpu", text)
        self.assertIn("HF_HUB_OFFLINE=1", text)
        self.assertRegex(text, r"(?m)^USER app")
        self.assertIn("/run/secrets/db_passwords", text)

    def test_dockerfile_pip_first_and_torch_no_deps(self):
        """12/15 빌드 실패: 오래된 pip 이 torch 저장소의 typing_extensions 를 버리고 소스로 만들다 멈춤.
        pip 을 먼저 올리고, torch 는 CPU 저장소에서 --no-deps 로 하나만, 나머지는 requirements.txt 로 PyPI 에서."""
        text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        run = re.search(r"(?ms)^RUN .*?(?=^\S|\Z)", text.split("COPY requirements.txt .", 1)[1]).group(0)
        upgrade = re.search(r"pip install --upgrade pip", run)
        self.assertIsNotNone(upgrade, "pip 을 올리지 않음")
        torch_cmd = re.search(r"pip install ([^&\\]*)--index-url https://download\.pytorch\.org/whl/cpu([^&\\]*)", run)
        self.assertIsNotNone(torch_cmd, "torch 를 CPU 저장소에서 깔지 않음")
        self.assertIn("--no-deps", torch_cmd.group(0))
        self.assertLess(upgrade.start(), torch_cmd.start())                # pip 을 먼저
        reqs = re.search(r"pip install -r /tmp/req\.txt", run)
        self.assertIsNotNone(reqs)
        self.assertLess(torch_cmd.start(), reqs.start())
        self.assertNotIn("--index-url", run[reqs.start():reqs.end()])       # 나머지는 PyPI
        self.assertRegex(run, r"grep -viE '\^\(pywin32\|torch\)=='")          # requirements 에서 torch 는 뺀다
        self.assertRegex(run, r"nvidia-\|triton")                           # CUDA 가 딸려 오면 실패

    def test_dockerignore(self):
        lines = {x.strip() for x in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()}
        for must in (".env", "*.env", "secrets/", ".venv/", ".hf-cache/", "dump/", ".git", ".claude/"):
            self.assertIn(must, lines)


if __name__ == "__main__":
    unittest.main()
