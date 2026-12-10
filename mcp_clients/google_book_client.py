"""Google Books MCP stdio client for the Toddler Book Finder agent.

Usage from project root:
    python -m mcp_clients.google_book_client "friendship toddler picture books"
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class GoogleBooksMCPClient:
    def __init__(self, project_root: str | Path | None = None):
        self.project_root = Path(project_root or Path(__file__).resolve().parents[1]).resolve()

    async def _call(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "mcp_servers.google_book_server"],
            cwd=str(self.project_root),
            env=dict(os.environ),
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool(tool_name, arguments=arguments)
                if getattr(result, "isError", False):
                    details = " ".join(getattr(block, "text", "") for block in result.content)
                    raise RuntimeError(f"Google Books MCP {tool_name} failed: {details}")
                structured = getattr(result, "structuredContent", None)
                if isinstance(structured, dict):
                    # Some MCP SDK versions wrap tool return objects in 'result'.
                    if "result" in structured and isinstance(structured["result"], dict):
                        return structured["result"]
                    return structured
                for block in result.content:
                    if getattr(block, "type", None) == "text":
                        try:
                            data = json.loads(block.text)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(data, dict):
                            return data
                raise RuntimeError(f"Google Books MCP {tool_name} returned no JSON object")

    async def search(
        self,
        query: str,
        max_results: int = 30,
        start_index: int = 0,
        language: str = "en",
        order_by: str = "relevance",
    ) -> dict[str, Any]:
        """Discover book candidates; caller should validate age/relevance and deduplicate."""
        return await self._call("search_books", {
            "query": query,
            "max_results": max_results,
            "start_index": start_index,
            "language": language,
            "order_by": order_by,
        })

    async def get_book_details(self, volume_id: str) -> dict[str, Any]:
        return await self._call("get_book_details", {"volume_id": volume_id})


async def _demo() -> None:
    query = " ".join(sys.argv[1:]) or "friendship toddler picture books"
    client = GoogleBooksMCPClient()
    results = await client.search(query=query, max_results=10)
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(_demo())
