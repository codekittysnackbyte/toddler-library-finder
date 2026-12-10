
"""Syosset Public Library MCP server (MCP SDK 2.x)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp_clients.syosset_library_client import SyossetLibraryClient

logging.basicConfig(level=logging.WARNING)

mcp = MCPServer("syosset-library")


def _validate(title: str, max_pages: int) -> str | None:
    if not title or not title.strip():
        return "title must not be empty"
    if not 1 <= max_pages <= 5:
        return "max_pages must be between 1 and 5"
    return None


def _lookup(
    operation: str,
    title: str,
    author: str | None,
    isbn: str | None,
    max_pages: int,
) -> dict[str, Any]:
    client = SyossetLibraryClient(timeout=20)
    method = getattr(client, operation)

    return method(
        title=title.strip(),
        author=author.strip() if author else None,
        isbn=isbn.strip() if isbn else None,
        max_pages=max_pages,
        pause_seconds=0.3,
    )


@mcp.tool()
async def search_library(
    title: str,
    author: str | None = None,
    isbn: str | None = None,
    max_pages: int = 3,
) -> dict[str, Any]:
    """Search for matching physical books in Syosset Library."""
    error = _validate(title, max_pages)
    if error:
        return {"status": "error", "error": error}

    try:
        return await asyncio.to_thread(
            _lookup, "search_library", title, author, isbn, max_pages
        )
    except Exception as exc:
        logging.exception("Syosset catalog search failed")
        return {
            "status": "error",
            "error": f"Catalog search failed: {type(exc).__name__}",
        }


@mcp.tool()
async def check_availability(
    title: str,
    author: str | None = None,
    isbn: str | None = None,
    max_pages: int = 3,
) -> dict[str, Any]:
    """Check physical book availability and shelf location."""
    error = _validate(title, max_pages)
    if error:
        return {"status": "error", "error": error}

    try:
        return await asyncio.to_thread(
            _lookup, "check_availability", title, author, isbn, max_pages
        )
    except Exception as exc:
        logging.exception("Syosset availability check failed")
        return {
            "status": "error",
            "error": f"Availability check failed: {type(exc).__name__}",
        }


if __name__ == "__main__":
    mcp.run(transport="stdio")
