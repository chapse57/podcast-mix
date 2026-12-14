"""훅 공용: 폴더 위치, harness.log 기록(비밀번호 가림), 훅 입력 읽기.

표준 라이브러리만 쓴다(훅은 torch·psycopg 없이도 돌아야 한다).
"""

import datetime
import json
import os
import re
import sys
from pathlib import Path

HOOK_DIR = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or HOOK_DIR.parent.parent)
LOG = Path(os.environ.get("HARNESS_LOG") or ROOT / ".claude" / "harness.log")
STATE = Path(os.environ.get("HARNESS_STATE") or HOOK_DIR / "state.json")

# 기록 전에 값을 가린다: PGPASSWORD=..., password=..., postgresql://user:비번@, -p비번 같은 꼴
_SECRET_PATTERNS = [
    (re.compile(r"(?i)\b(PGPASSWORD|PASSWORD|PASSWD|PWD|SECRET|TOKEN|API_KEY)(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"),
     r"\1\2***"),
    (re.compile(r"(?i)(\w+://[^:/\s@]+:)[^@\s]+@"), r"\1***@"),
    (re.compile(r"(?i)(\$env:\w*(?:PASS|SECRET|TOKEN)\w*\s*=\s*)(\"[^\"]*\"|'[^']*'|\S+)"), r"\1***"),
]


def redact(text):
    for pat, rep in _SECRET_PATTERNS:
        text = pat.sub(rep, text)
    return text


def one_line(text, limit=200):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit] + "…"


def log(kind, *fields):
    """harness.log 에 한 줄: '시각 | 종류 | 칸...'. 비밀번호 꼴은 가리고 줄바꿈은 없앤다."""
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = " | ".join([stamp, kind] + [one_line(redact(str(f))) for f in fields])
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass   # 기록 실패로 훅 판단이 바뀌면 안 된다


def read_input():
    raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    return json.loads(raw) if raw.strip() else {}


def emit(obj):
    sys.stdout.buffer.write(json.dumps(obj, ensure_ascii=False).encode("utf-8"))
    sys.stdout.flush()


def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(state):
    try:
        STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass
