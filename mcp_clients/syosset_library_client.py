"""Read-only Syosset Public Library catalog client (Vega API).

Unofficial integration based on the public catalog's observed requests.
Confirm vendor permission and rate limits before automated/bulk use.

Install: pip install requests
Try: python syosset_library_client.py "Stick and Stone" --author "Beth Ferry"
"""

from __future__ import annotations

import argparse
import json
import re
import time
import unicodedata
from difflib import SequenceMatcher
from typing import Any, Optional

import requests

API_URL = "https://na2.iiivega.com/api/search-result/search/format-groups"
CATALOG_DOMAIN = "syosp.na2.iiivega.com"
HEADERS = {
    "Accept": "application/json",
    "Content-Type": "application/json",
    "Api-Version": "2",
    "Iii-Customer-Domain": CATALOG_DOMAIN,
    "Iii-Host-Domain": CATALOG_DOMAIN,
}


def _normalize(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.casefold().replace("&", " and ")
    return " ".join(re.findall(r"[a-z0-9]+", text))


def _author_matches(expected: str, catalog: str) -> bool:
    if not expected:
        return True
    a, b = _normalize(expected), _normalize(catalog)
    if not a or not b:
        return False
    # Handles both "Beth Ferry" and "Ferry, Beth." without relying on word order.
    wa, wb = set(a.split()), set(b.split())
    return wa == wb or (len(wa) >= 2 and wa.issubset(wb))


def _isbn(value: Any) -> str:
    return re.sub(r"[^0-9X]", "", str(value or "").upper())


def _tab_is_physical_book(tab: dict[str, Any]) -> bool:
    return (tab.get("type") or "").lower() == "physical" and (tab.get("name") or "").lower() == "book"


def _isbns_from_tab(tab: dict[str, Any]) -> set[str]:
    values: list[Any] = []
    identified = (tab.get("identifiedBy") or {}).get("isbn") or []
    values.extend(identified if isinstance(identified, list) else [identified])
    identifier = (tab.get("identifiers") or {}).get("isbn")
    if identifier:
        values.extend(identifier if isinstance(identifier, list) else [identifier])
    return {x for x in map(_isbn, values) if x}


class SyossetLibraryClient:
    """Small read-only client for the observed Syosset Vega search endpoint."""

    def __init__(self, timeout: float = 20, session: Optional[requests.Session] = None):
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers.update(HEADERS)

    def _search_page(self, query: str, page: int, page_size: int) -> dict[str, Any]:
        payload = {
            "searchText": query,
            "sorting": "relevance",
            "sortOrder": "asc",
            "searchType": "everything",
            "pageNum": page,
            "pageSize": page_size,
            "resourceType": "FormatGroup",
        }
        response = self.session.post(API_URL, json=payload, timeout=self.timeout)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise ValueError("Unexpected catalog search response")
        return data

    def search_library(
        self,
        title: str,
        author: Optional[str] = None,
        isbn: Optional[str] = None,
        *,
        max_pages: int = 3,
        page_size: int = 10,
        pause_seconds: float = 0.2,
    ) -> dict[str, Any]:
        """Find a physical book, using strict title/author or exact ISBN matching.

        Returns status: matched | not_found | ambiguous | error. A match is not
        automatically available; inspect the returned availability field.
        """
        if not title or not title.strip():
            raise ValueError("title must not be empty")
        if max_pages < 1 or page_size < 1:
            raise ValueError("max_pages and page_size must be positive")

        requested_isbn = _isbn(isbn)
        expected_title = _normalize(title)
        matches: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str]] = set()
        pages_checked = 0
        try:
            for page in range(max_pages):
                if page and pause_seconds > 0:
                    time.sleep(pause_seconds)
                data = self._search_page(title, page, page_size)
                pages_checked += 1
                for record in data["data"]:
                    if not isinstance(record, dict):
                        continue
                    catalog_title = str(record.get("title") or "")
                    catalog_author = str((record.get("primaryAgent") or {}).get("label") or "")
                    norm_title = _normalize(catalog_title)
                    # Only exact normalized titles, or very close title variants.
                    title_score = SequenceMatcher(None, expected_title, norm_title).ratio()
                    title_ok = norm_title == expected_title or (title_score >= 0.94 and
                        (expected_title in norm_title or norm_title in expected_title))
                    author_ok = _author_matches(author or "", catalog_author)
                    for tab in record.get("materialTabs") or []:
                        if not isinstance(tab, dict) or not _tab_is_physical_book(tab):
                            continue
                        tab_isbns = _isbns_from_tab(tab)
                        isbn_ok = bool(requested_isbn and requested_isbn in tab_isbns)
                        # ISBN is a strong identifier but still require author match
                        # if supplied; otherwise require title and author match.
                        if not author_ok or not (isbn_ok or title_ok):
                            continue
                        key = (str(record.get("id")), str(tab.get("itemEditionRecordId")), str(tab.get("callNumber")))
                        if key in seen:
                            continue
                        seen.add(key)
                        status = ((tab.get("availability") or {}).get("status") or {}).get("general") or "Unknown"
                        matches.append({
                            "title": catalog_title,
                            "author": catalog_author,
                            "isbn": sorted(tab_isbns),
                            "format_group_id": record.get("id"),
                            "bib_id": tab.get("itemEditionRecordId"),
                            "availability": status,
                            "available": str(status).casefold() == "available",
                            "location": tab.get("itemLibrary"),
                            "location_code": tab.get("itemLibraryCode"),
                            "call_number": tab.get("callNumber"),
                            "physical_item_count": tab.get("itemCount"),
                            "match_method": "isbn" if isbn_ok else "title_author" if author else "title",
                            "_score": (3 if isbn_ok else 2 if norm_title == expected_title else 1),
                        })
                total_pages = data.get("totalPages")
                if not data["data"] or (isinstance(total_pages, int) and page + 1 >= total_pages):
                    break
        except (requests.RequestException, ValueError) as exc:
            return {
                "library": "Syosset Public Library", "status": "error",
                "query": {"title": title, "author": author, "isbn": isbn},
                "error": str(exc), "pages_checked": pages_checked,
            }

        matches.sort(key=lambda x: (x["_score"], x["available"]), reverse=True)
        for match in matches:
            match.pop("_score", None)
        # Distinct editions or multiple records may be valid. Do not silently
        # declare one definitive match when the search is title-only.
        status = "not_found" if not matches else "matched" if len(matches) == 1 else "ambiguous"
        return {
            "library": "Syosset Public Library",
            "status": status,
            "query": {"title": title, "author": author, "isbn": isbn},
            "matches": matches,
            "pages_checked": pages_checked,
            "note": "Catalog availability is a point-in-time status; item count is not available-copy count.",
        }

    def check_availability(self, title: str, author: Optional[str] = None,
                           isbn: Optional[str] = None, **kwargs: Any) -> dict[str, Any]:
        """Return physical availability for a reliably identified book.

        If several physical editions match, return them all instead of guessing.
        """
        result = self.search_library(title, author, isbn, **kwargs)
        if result["status"] in {"error", "not_found"}:
            return result
        matches = result["matches"]
        result["any_available"] = any(m["available"] for m in matches)
        result["availability"] = (
            "Available" if result["any_available"] else
            "Not currently available" if all(m["availability"] != "Unknown" for m in matches)
            else "Unknown"
        )
        return result


def search_library(title: str, author: Optional[str] = None,
                   isbn: Optional[str] = None, **kwargs: Any) -> dict[str, Any]:
    """Convenience function for agent and MCP integrations."""
    return SyossetLibraryClient().search_library(title, author, isbn, **kwargs)


def check_availability(title: str, author: Optional[str] = None,
                       isbn: Optional[str] = None, **kwargs: Any) -> dict[str, Any]:
    """Convenience function for agent and MCP integrations."""
    return SyossetLibraryClient().check_availability(title, author, isbn, **kwargs)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Check Syosset Public Library physical books")
    parser.add_argument("title", nargs="?", default="Stick and Stone")
    parser.add_argument("--author", default="Beth Ferry")
    parser.add_argument("--isbn")
    parser.add_argument("--max-pages", type=int, default=3)
    args = parser.parse_args()
    print(json.dumps(check_availability(args.title, args.author, args.isbn,
                                        max_pages=args.max_pages), indent=2))
