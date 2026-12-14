"""Claude 데스크톱 앱이 띄우는 입구 (stdio). 어느 폴더에서 띄워도 되게 저장소 뿌리를 sys.path 에 넣는다.

  <저장소>\\.venv\\Scripts\\python.exe <저장소>\\mcp_server\\run.py
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("HF_HUB_OFFLINE", "1")   # 모델은 .hf-cache 에 이미 있다. 앱 실행 중 내려받지 않는다

from mcp_server import calllog  # noqa: E402
from mcp_server.server import build_server, warm_up  # noqa: E402


def main():
    server = build_server()
    calllog.to_stderr(f"호출 기록: {server.log_path} (작업 폴더 {os.getcwd()})")  # 앱 로그에서 위치를 바로 보게
    warm_up(server.searcher)
    server.run("stdio")


if __name__ == "__main__":
    main()
