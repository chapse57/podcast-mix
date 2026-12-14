"""MCP 서버: 도구 search_episodes 하나.

한국어 질문은 Claude 앱이 영어로 바꿔 query 로 넘기고, 도구는 후보만 돌려준다. 답(추천 문장)은 Claude 앱이 만든다.
"""

import threading
from typing import Annotated

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from mcp_server.searcher import DEFAULT_LIMIT, MAX_LIMIT, Searcher

INSTRUCTIONS = (
    "Podcast Mix: finds English-language podcast episodes for a listener's request. "
    "If the user writes in Korean (or any other language), translate the request into one natural English "
    "sentence before calling search_episodes. The tool only returns candidates; pick and explain them yourself, "
    "answering in the user's language, and include each episode link.")

TOOL_DESCRIPTION = (
    "Search podcast episodes by meaning (multilingual-e5 embedding, episodes without real show notes or not in "
    "English are filtered out). `query` must be an English sentence describing what the listener wants, e.g. "
    "'I need relationship advice'. Returns up to `limit` candidates ordered by similarity, each with channel, "
    "title, the start of the show notes (ads and links removed), an episode link and a similarity score.")


def build_server(searcher=None):
    searcher = searcher or Searcher()
    server = MCPServer("podcast-mix", instructions=INSTRUCTIONS)

    @server.tool(name="search_episodes", description=TOOL_DESCRIPTION)
    async def search_episodes(
            query: Annotated[str, Field(min_length=1, description="English sentence (translate Korean first)")],
            limit: Annotated[int, Field(ge=1, le=MAX_LIMIT, description=f"1-{MAX_LIMIT}")] = DEFAULT_LIMIT,
    ) -> dict:
        try:
            results = await anyio.to_thread.run_sync(searcher.search, query, limit)
        except ValueError as e:
            raise ToolError(str(e)) from e
        return {"query": query, "results": results}

    server.searcher = searcher
    return server


def warm_up(searcher):
    """모델 올리기와 거르기 목록 계산을 미리 해 둔다(첫 질문이 느리지 않게). 실패해도 첫 질문 때 다시 한다."""
    def work():
        try:
            searcher.encode("warm up")
            with searcher._lock:
                searcher.excluded(searcher.conn())
        except Exception:  # noqa: BLE001  stdout 은 MCP 통신용이라 아무것도 찍지 않는다
            pass
    threading.Thread(target=work, daemon=True).start()
