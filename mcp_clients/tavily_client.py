
"""
Tavily MCP client for the Toddler Book Finder agent.

Connects to Tavily's hosted MCP server using Streamable HTTP.

Designed for an MCP SDK that:
- Accepts http_client= with httpx2.AsyncClient
- Returns (read, write) transport streams
- May not expose CallToolResult.isError
"""

import json
import os
from typing import Any

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


SERVER_URL = "https://mcp.tavily.com/mcp/"


class TavilyMCPClient:
    def __init__(self, server_url: str = SERVER_URL):
        self.server_url = server_url

    async def search(
        self,
        query: str,
        max_results: int = 5,
        search_depth: str = "basic",
        debug: bool = False,
    ) -> dict[str, Any]:
        """
        Search the web using Tavily's MCP server.

        Returns a normalized dictionary containing:
        - source
        - query
        - tool
        - content
        """

        api_key = os.getenv("TAVILY_API_KEY")

        if not api_key:
            raise RuntimeError(
                "TAVILY_API_KEY is not configured."
            )

        if not query or not query.strip():
            raise ValueError(
                "Search query cannot be empty."
            )

        if max_results < 1:
            raise ValueError(
                "max_results must be at least 1."
            )

        headers = {
            "Authorization": f"Bearer {api_key}"
        }

        async with httpx2.AsyncClient(
            headers=headers,
            timeout=httpx2.Timeout(30.0, read=300.0),
            follow_redirects=True,
        ) as http_client:

            async with streamable_http_client(
                self.server_url,
                http_client=http_client,
            ) as (read, write):

                async with ClientSession(read, write) as session:

                    # 1. Initialize the MCP session.
                    await session.initialize()

                    # 2. Discover available tools.
                    tools_response = await session.list_tools()

                    tool_names = [
                        tool.name
                        for tool in tools_response.tools
                    ]

                    print("Connected to Tavily MCP server.")
                    print("Available tools:", tool_names)

                    # 3. Find Tavily search tool.
                    search_tool = next(
                        (
                            tool
                            for tool in tools_response.tools
                            if tool.name in (
                                "tavily-search",
                                "tavily_search",
                            )
                        ),
                        None,
                    )

                    if search_tool is None:
                        raise RuntimeError(
                            "Tavily search tool not found. "
                            f"Available tools: {tool_names}"
                        )

                    # 4. Call the MCP tool.
                    arguments = {
                        "query": query,
                        "max_results": max_results,
                        "search_depth": search_depth,
                    }

                    result = await session.call_tool(
                        search_tool.name,
                        arguments=arguments,
                    )

                    # 5. Inspect the response if debugging.
                    if debug:
                        print("\n=== MCP RESPONSE DEBUG ===")
                        print("Result type:", type(result))

                        if hasattr(result, "model_dump"):
                            print(
                                json.dumps(
                                    result.model_dump(
                                        mode="json"
                                    ),
                                    indent=2,
                                    ensure_ascii=False,
                                    default=str,
                                )
                            )
                        else:
                            print(repr(result))

                    # 6. Check for MCP tool errors.
                    # Some SDK versions don't expose isError.
                    is_error = getattr(
                        result,
                        "isError",
                        False,
                    )

                    if is_error:
                        error_messages = [
                            item.text
                            for item in result.content
                            if getattr(
                                item,
                                "type",
                                None,
                            ) == "text"
                        ]

                        raise RuntimeError(
                            "Tavily MCP search failed: "
                            + "\n".join(error_messages)
                        )

                    # 7. Extract response content.
                    content = []

                    for item in result.content:
                        if getattr(item, "type", None) == "text":
                            try:
                                content.append(
                                    json.loads(item.text)
                                )
                            except json.JSONDecodeError:
                                content.append(item.text)

                    # Normalize Tavily results nested in MCP content blocks.
                    def unpack(value: Any, depth: int = 0) -> list[dict[str, Any]]:
                        if depth > 6:
                            return []
                        if isinstance(value, str):
                            try:
                                return unpack(json.loads(value), depth + 1)
                            except (ValueError, TypeError):
                                return []
                        if isinstance(value, list):
                            output: list[dict[str, Any]] = []
                            for entry in value:
                                output.extend(unpack(entry, depth + 1))
                            return output
                        if isinstance(value, dict):
                            for key in ("results", "content", "data", "result"):
                                if key in value:
                                    found = unpack(value[key], depth + 1)
                                    if found:
                                        return found
                            if value.get("url") and (value.get("title") or value.get("content")):
                                return [value]
                        return []

                    structured = getattr(result, "structuredContent", None)
                    results = unpack(structured) or unpack(content)
                    seen: set[str] = set()
                    unique: list[dict[str, Any]] = []
                    for entry in results:
                        url = str(entry.get("url") or "").strip()
                        if url and url in seen:
                            continue
                        if url:
                            seen.add(url)
                        unique.append(entry)
                    return {
                        "source": "tavily",
                        "query": query,
                        "tool": search_tool.name,
                        "content": content,
                        "results": unique,
                    }
