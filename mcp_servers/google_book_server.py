"""Google Books discovery MCP server (MCP Python SDK 2.x).

Run with: python -m mcp_servers.google_book_server
The server communicates over stdio; do not print to stdout.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from mcp.server.mcpserver import MCPServer

API_BASE = "https://www.googleapis.com/books/v1/volumes"
API_TIMEOUT_SECONDS = 20
mcp = MCPServer("google-books-discovery")


def _get_json(url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Make a bounded Google Books request without extra HTTP dependencies."""
    if params:
        url = f"{url}?{urlencode(params)}"
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "ToddlerBookFinder/1.0"})
    try:
        with urlopen(request, timeout=API_TIMEOUT_SECONDS) as response:
            payload = json.load(response)
    except HTTPError as exc:
        detail = exc.read(500).decode("utf-8", errors="replace")
        raise RuntimeError(f"Google Books API HTTP {exc.code}: {detail}") from exc
    except (URLError, TimeoutError) as exc:
        raise RuntimeError(f"Google Books API connection failed: {exc}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("Unexpected Google Books API response format")
    return payload


def _params(**kwargs: Any) -> dict[str, Any]:
    params = dict(kwargs)
    key = os.environ.get("GOOGLE_BOOKS_API_KEY", "").strip()
    if key:
        params["key"] = key
    return params


def _normalize(item: dict[str, Any]) -> dict[str, Any]:
    info = item.get("volumeInfo") or {}
    identifiers = info.get("industryIdentifiers") or []
    isbn_13 = next((i.get("identifier") for i in identifiers if i.get("type") == "ISBN_13"), None)
    isbn_10 = next((i.get("identifier") for i in identifiers if i.get("type") == "ISBN_10"), None)
    return {
        "source": "google_books",
        "volume_id": item.get("id"),
        "title": info.get("title"),
        "subtitle": info.get("subtitle"),
        "authors": info.get("authors") or [],
        "publisher": info.get("publisher"),
        "published_date": info.get("publishedDate"),
        "description": info.get("description"),
        "categories": info.get("categories") or [],
        "page_count": info.get("pageCount"),
        "language": info.get("language"),
        "isbn_13": isbn_13,
        "isbn_10": isbn_10,
        "info_link": info.get("infoLink"),
        "thumbnail": (info.get("imageLinks") or {}).get("thumbnail"),
        "average_rating": info.get("averageRating"),
        "ratings_count": info.get("ratingsCount"),
        "age_min": None,  # Google Books doesn't reliably supply ages.
        "age_max": None,
    }


@mcp.tool()
async def search_books(query: str, max_results: int = 10, start_index: int = 0) -> dict[str, Any]:
    """Discover books in Google Books by keyword; returns structured candidates.

    This is an independent external book discovery tool, not just enrichment.
    Up to 40 results can be requested per call; paginate using start_index.
    """
    query = query.strip()
    if not query:
        raise ValueError("query must not be empty")
    if not 1 <= max_results <= 40:
        raise ValueError("max_results must be between 1 and 40")
    if not 0 <= start_index <= 1000:
        raise ValueError("start_index must be between 0 and 1000")

    data = await asyncio.to_thread(
        _get_json,
        API_BASE,
        _params(q=query, maxResults=max_results, startIndex=start_index, printType="books"),
    )
    books = [_normalize(item) for item in data.get("items", []) if isinstance(item, dict)]
    return {
        "source": "google_books",
        "query": query,
        "total_items": data.get("totalItems", 0),
        "start_index": start_index,
        "returned_count": len(books),
        "books": books,
    }


@mcp.tool()
async def get_book_details(volume_id: str) -> dict[str, Any]:
    """Retrieve structured details for one Google Books volume ID."""
    volume_id = volume_id.strip()
    if not volume_id or "/" in volume_id or "?" in volume_id:
        raise ValueError("Invalid volume_id")
    data = await asyncio.to_thread(
        _get_json,
        f"{API_BASE}/{quote(volume_id, safe='')}",
        _params(),
    )
    return _normalize(data)


if __name__ == "__main__":
    mcp.run(transport="stdio")
