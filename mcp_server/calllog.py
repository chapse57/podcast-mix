"""search_episodes 호출 기록. 한 번 부를 때마다 calls.log 에 JSON 한 줄.

  {"time": "2026-12-14T21:03:05+09:00", "query": "...", "limit": 5,
   "results": [{"rank": 1, "episode_id": 123}, ...], "elapsed_ms": 412}
  검색이 실패하면 results 대신 "error": "..."

- 기록에 실패해도(폴더 없음, 권한, 디스크) 검색은 그대로 돌려준다. 대신 stderr 에 한 줄 남긴다
  (stdout 은 MCP 통신용이라 쓰지 않는다. 앱은 stderr 를 Logs\mcp-server-podcast-mix.log 에 모은다)
- 파일 위치: 환경 변수 PODCAST_MCP_LOG, 없으면 이 파일 옆 mcp_server/calls.log (절대 경로라 작업 폴더와 무관, git 제외)
"""

import json
import os
import sys
import threading
from datetime import datetime
from pathlib import Path

LOG_ENV = "PODCAST_MCP_LOG"
DEFAULT_PATH = Path(__file__).resolve().parent / "calls.log"

_lock = threading.Lock()


def default_path():
    return Path(os.environ.get(LOG_ENV) or DEFAULT_PATH)


def record(path, query, limit, results=None, elapsed=0.0, error=None):
    """한 줄 덧붙인다. 성공하면 True, 실패하면 False (예외를 밖으로 내지 않는다)."""
    try:
        entry = {"time": datetime.now().astimezone().isoformat(timespec="seconds"),
                 "query": query, "limit": limit}
        if error is None:
            entry["results"] = [{"rank": r.get("rank"), "episode_id": r.get("episode_id")} for r in results or []]
        else:
            entry["error"] = str(error)
        entry["elapsed_ms"] = round(elapsed * 1000)
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with _lock, open(path, "a", encoding="utf-8") as f:
            f.write(line)
        return True
    except Exception as e:  # noqa: BLE001  기록은 덤이다. 검색을 막지 않는다
        to_stderr(f"calls.log 기록 실패 ({path}): {type(e).__name__}: {e}")
        return False


def to_stderr(message):
    """stderr 에 한 줄. 이것마저 실패해도(stderr 가 없음·닫힘) 조용히 넘긴다.
    print(file=None) 은 stdout 으로 가서 MCP 통신을 깨므로 sys.stderr.write 를 직접 쓴다."""
    try:
        sys.stderr.write(f"[podcast-mix] {message}\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass
