"""Toddler book agent: local RAG -> Google Books discovery -> Tavily fallback.

Run from project root:
    python -m agent.orchestrator "Recommend 20 picture books about friendship for toddlers ages 2 to 3" --top-k 30 --external

Local-only mode remains available by omitting --external.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from agent.sufficiency_evaluator import SufficiencyDecision, SufficiencyEvaluator, _AWARD_PATTERN
from retrieval.retriever import BookRetriever


class CandidateReview(BaseModel):
    index: int
    accept: bool
    reason: str


class CandidateReviews(BaseModel):
    reviews: list[CandidateReview] = Field(default_factory=list)


class AgentResult(BaseModel):
    query: str
    status: Literal[
        "completed", "partial_results", "needs_external_search", "evaluation_error",
        "external_search_completed", "external_search_error",
    ]
    books: list[dict[str, Any]] = Field(default_factory=list)
    decision: SufficiencyDecision
    retrieved_count: int
    returned_count: int
    external_search_performed: bool = False
    missing_count: int | None = None
    external_search_query: str | None = None
    external_search_results: dict[str, Any] | None = None
    external_search_error: str | None = None
    google_books_count: int = 0
    tavily_books_count: int = 0
    google_books_error: str | None = None
    extraction_error: str | None = None
    library_checked_count: int = 0
    library_error_count: int = 0
    google_books_diagnostics: dict[str, Any] = Field(default_factory=dict)
    tavily_diagnostics: dict[str, Any] = Field(default_factory=dict)


def _key(book: dict[str, Any]) -> str:
    """Deduplicate editions and cross-source matches by title and primary author."""
    title = str(book.get("title") or "")
    authors = book.get("authors") or []
    author = book.get("author") or (authors[0] if authors else "")
    def clean(value: Any) -> str:
        return re.sub(r"[^a-z0-9]", "", str(value).casefold())
    return f"{clean(title)}:{clean(author)}"


def _missing(count: int | None, books: list[dict[str, Any]]) -> int | None:
    return max(0, count - len(books)) if count is not None else None


class BookAgent:
    def __init__(
        self,
        retriever: BookRetriever | None = None,
        evaluator: SufficiencyEvaluator | None = None,
        tavily_client: Any | None = None,
        google_books_client: Any | None = None,
        llm: Any | None = None,
        external_extractor: Any | None = None,
    ) -> None:
        self.retriever = retriever if retriever is not None else BookRetriever()
        self.evaluator = evaluator if evaluator is not None else SufficiencyEvaluator()
        self.tavily_client = tavily_client
        self.google_books_client = google_books_client
        self.llm = llm
        self.external_extractor = external_extractor

    def run(self, query: str, top_k: int = 20) -> AgentResult:
        query = (query or "").strip()
        if not query:
            raise ValueError("Query must not be empty")
        if top_k < 1:
            raise ValueError("top_k must be positive")
        retrieved = self.retriever.search(query, top_k=top_k)
        decision = self.evaluator.evaluate(query, retrieved)
        by_id = {int(book["book_id"]): book for book in retrieved}
        selected = [by_id[i] for i in decision.relevant_book_ids if i in by_id]
        if _AWARD_PATTERN.search(query):
            selected = [book for book in selected if book.get("awards")]
        if decision.requested_count is not None:
            selected = selected[:decision.requested_count]
        status = ("evaluation_error" if decision.status == "llm_error"
                  else "completed" if decision.sufficient else "needs_external_search")
        return AgentResult(
            query=query, status=status, books=selected, decision=decision,
            retrieved_count=len(retrieved), returned_count=len(selected),
            missing_count=_missing(decision.requested_count, selected),
        )

    def _review_google_books(self, query: str, candidates: list[dict[str, Any]], batch_size: int = 10, diagnostics: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Qwen must explicitly accept each candidate. Fail closed on LLM errors."""
        if self.llm is None:
            from llm.ollama_client import OllamaClient
            self.llm = OllamaClient()
        accepted: list[dict[str, Any]] = []
        if diagnostics is not None:
            diagnostics["review_batches"] = 0
            diagnostics["reviewed_count"] = 0
            diagnostics["rejected_count"] = 0
            diagnostics["rejection_reasons"] = []
        for start in range(0, len(candidates), batch_size):
            batch = candidates[start:start + batch_size]
            concise = [{
                "index": i, "title": b.get("title"), "authors": b.get("authors"),
                "subtitle": b.get("subtitle"), "description": str(b.get("description") or "")[:1300],
                "categories": b.get("categories"), "page_count": b.get("page_count"),
            } for i, b in enumerate(batch)]
            result = self.llm.generate_structured(
                system_prompt=(
                    "You evaluate Google Books search results for a children's book recommendation agent. "
                    "Accept only actual children's story/picture/board books that fit the USER'S TOPIC and "
                    "stated AGE or plausible read-aloud suitability. Reject books for adults, teaching manuals, "
                    "off-topic books, and books clearly aimed at substantially older children. "
                    "Use ONLY supplied metadata; do not invent age ranges or facts. "
                    "If evidence is insufficient, reject. Return exactly one review for each index. "
                    "Awards are required ONLY if the user explicitly requests award-winning books; "
                    "when awards are requested, reject Google Books candidates because no verified awards are supplied."
                ),
                user_prompt=json.dumps({"user_request": query, "candidates": concise}, ensure_ascii=False),
                response_model=CandidateReviews,
            )
            # Record missing reviews separately from explicit Qwen rejections.
            reviews = list(result.reviews)
            indexed = {r.index: r for r in reviews if 0 <= r.index < len(batch)}
            if diagnostics is not None:
                diagnostics["review_batches"] += 1
                diagnostics["reviewed_count"] += len(batch)
                diagnostics.setdefault("review_batch_details", []).append({
                    "batch_start": start, "expected": len(batch),
                    "received": len(reviews), "valid_indices": sorted(indexed),
                    "missing_indices": [i for i in range(len(batch)) if i not in indexed],
                    "accepted_indices": [i for i, r in indexed.items() if r.accept],
                })
                diagnostics["rejection_reasons"].extend(
                    {"title": batch[i].get("title"), "reason": r.reason}
                    for i, r in indexed.items() if not r.accept
                )
                diagnostics.setdefault("unreviewed_candidates", []).extend(
                    {"title": batch[i].get("title"), "reason": "No valid Qwen review returned"}
                    for i in range(len(batch)) if i not in indexed
                )
            accepted_indices = {i for i, r in indexed.items() if r.accept}
            for i in sorted(accepted_indices):
                book = dict(batch[i])
                authors = book.get("authors") or []
                book["author"] = authors[0] if authors else ""
                book["verification_status"] = "llm_metadata_screened"
                book["awards"] = []
                accepted.append(book)
        if diagnostics is not None:
            diagnostics["accepted_count"] = len(accepted)
            diagnostics["rejected_count"] = diagnostics["reviewed_count"] - len(accepted)
            diagnostics["rejection_reasons"] = diagnostics["rejection_reasons"][:30]
            diagnostics["unreviewed_count"] = len(diagnostics.get("unreviewed_candidates", []))
            diagnostics["unreviewed_candidates"] = diagnostics.get("unreviewed_candidates", [])[:30]
        return accepted

    @staticmethod
    def _merge(existing: list[dict[str, Any]], new: list[dict[str, Any]], limit: int | None) -> list[dict[str, Any]]:
        output = list(existing)
        seen = {_key(b) for b in output}
        for book in new:
            key = _key(book)
            if not book.get("title") or not key or key in seen:
                continue
            seen.add(key)
            output.append(book)
            if limit is not None and len(output) >= limit:
                break
        return output

    async def run_with_external_search(
        self, query: str, top_k: int = 20, max_web_results: int = 10,
        max_google_results: int = 30, use_tavily: bool = True,
    ) -> AgentResult:
        if max_web_results < 1 or not 1 <= max_google_results <= 40:
            raise ValueError("max_web_results must be positive and max_google_results must be 1..40")
        local = await asyncio.to_thread(self.run, query, top_k)
        if local.status == "evaluation_error" or not local.decision.needs_external_search:
            return local

        books = list(local.books)
        limit = local.decision.requested_count
        errors: list[str] = []
        google_count = 0
        tavily_count = 0
        google_error = None
        extraction_error = None
        google_query = query  # Google Books discovers books independently; not just enrichment.
        google_raw: dict[str, Any] | None = None
        tavily_raw: dict[str, Any] | None = None
        tavily_query: str | None = None
        attempted = False
        google_diag: dict[str, Any] = {"attempted": False, "raw_count": 0, "valid_count": 0, "unique_count": 0, "accepted_count": 0, "added_count": 0}
        tavily_diag: dict[str, Any] = {"attempted": False, "raw_result_count": 0, "extracted_count": 0, "added_count": 0}

        # Google Books first. Its catalog results are screened by Qwen before merging.
        try:
            if self.google_books_client is None:
                from mcp_clients.google_book_client import GoogleBooksMCPClient
                self.google_books_client = GoogleBooksMCPClient()
            attempted = True
            google_diag["attempted"] = True
            google_raw = await self.google_books_client.search(query=google_query, max_results=max_google_results)
            candidates = google_raw.get("books", [])
            google_diag["raw_count"] = len(candidates) if isinstance(candidates, list) else 0
            if not isinstance(candidates, list):
                raise ValueError("Google Books response did not contain a books list")
            candidates = [b for b in candidates if isinstance(b, dict) and b.get("title")]
            google_diag["valid_count"] = len(candidates)
            # Avoid LLM calls on duplicate editions or existing local titles.
            existing_keys = {_key(b) for b in books}
            unique: list[dict[str, Any]] = []
            for book in candidates:
                k = _key(book)
                if k not in existing_keys:
                    existing_keys.add(k)
                    unique.append(book)
            google_diag["unique_count"] = len(unique)
            google_diag["duplicate_or_existing_count"] = len(candidates) - len(unique)
            approved = await asyncio.to_thread(self._review_google_books, query, unique, 10, google_diag)
            before = len(books)
            books = self._merge(books, approved, limit)
            google_count = len(books) - before
            google_diag["added_count"] = google_count
        except Exception as exc:
            google_error = f"{type(exc).__name__}: {exc}"
            google_diag["error"] = google_error
            errors.append(f"Google Books: {google_error}")

        # Tavily is a fallback only when Google Books has not filled the requested count.
        # For uncounted queries, the sufficiency evaluator's request for external search
        # still permits Tavily to add curated candidates.
        if use_tavily and (limit is None or len(books) < limit):
            needed = _missing(limit, books)
            titles = [str(b.get("title") or "") for b in books if b.get("title")]
            tavily_query = (f"{query}. Find {needed} ADDITIONAL distinct children's books with titles and authors. "
                            if needed is not None else f"{query}. Find additional distinct children's books with titles and authors. ")
            if titles:
                tavily_query += "Exclude these existing titles: " + "; ".join(titles[:25]) + ". "
            tavily_query += "Prefer reputable publishers, libraries, and curated book lists."
            try:
                if self.tavily_client is None:
                    from mcp_clients.tavily_client import TavilyMCPClient
                    self.tavily_client = TavilyMCPClient()
                attempted = True
                tavily_diag["attempted"] = True
                tavily_raw = await self.tavily_client.search(
                    query=tavily_query, max_results=max_web_results, search_depth="basic"
                )
                if isinstance(tavily_raw, dict):
                    raw_results = tavily_raw.get("results", [])
                    tavily_diag["raw_result_count"] = len(raw_results) if isinstance(raw_results, list) else 0
                    tavily_diag["response_keys"] = list(tavily_raw.keys())
                    tavily_diag["content_count"] = len(tavily_raw.get("content", [])) if isinstance(tavily_raw.get("content"), list) else 0
                    tavily_diag["result_sample"] = [
                        {"title": str(r.get("title", ""))[:120], "url": str(r.get("url", ""))[:200]}
                        for r in raw_results[:3] if isinstance(r, dict)
                    ]
                # Tavily web pages are evidence, not validated book records. Reuse
                # existing extractor if its interface supports the following call.
                if self.external_extractor is None:
                    from agent.external_book_extractor import ExternalBookExtractor
                    self.external_extractor = ExternalBookExtractor()
                extractor = self.external_extractor
                if hasattr(extractor, "extract"):
                    try:
                        extracted = await asyncio.to_thread(
                            extractor.extract, query=query, search_results=tavily_raw,
                            existing_books=books, max_books=needed or max_web_results,
                        )
                    except TypeError:
                        # Some Phase 3A implementations accept positional arguments.
                        extracted = await asyncio.to_thread(extractor.extract, query, tavily_raw, books)
                else:
                    raise RuntimeError("ExternalBookExtractor has no extract() method")
                if isinstance(extracted, dict):
                    extracted = extracted.get("books", [])
                if not isinstance(extracted, list):
                    raise ValueError("Tavily extractor did not return a list of books")
                extracted = [b for b in extracted if isinstance(b, dict) and b.get("title")]
                tavily_diag["extracted_count"] = len(extracted)
                # Award requests require verified award evidence, not just web claims.
                if _AWARD_PATTERN.search(query):
                    extracted = [b for b in extracted if b.get("awards")]
                before = len(books)
                books = self._merge(books, extracted, limit)
                tavily_count = len(books) - before
                tavily_diag["added_count"] = tavily_count
            except Exception as exc:
                extraction_error = f"{type(exc).__name__}: {exc}"
                tavily_diag["error"] = extraction_error
                errors.append(f"Tavily: {extraction_error}")

        missing = _missing(limit, books)
        status: str = "completed" if missing == 0 else "partial_results" if books else "external_search_error"
        if limit is None:
            status = "external_search_completed" if not errors else "partial_results"
        return local.model_copy(update={
            "status": status,
            "books": books,
            "returned_count": len(books),
            "missing_count": missing,
            "external_search_performed": attempted,
            "external_search_query": tavily_query or google_query,
            "external_search_results": {"google_books": google_raw, "tavily": tavily_raw},
            "external_search_error": "; ".join(errors) or None,
            "google_books_count": google_count,
            "tavily_books_count": tavily_count,
            "google_books_error": google_error,
            "extraction_error": extraction_error,
            "google_books_diagnostics": google_diag,
            "tavily_diagnostics": tavily_diag,
        })


    async def run_with_library_search(
        self,
        query: str,
        top_k: int = 20,
        max_web_results: int = 10,
        max_google_results: int = 30,
        use_tavily: bool = True,
        check_library: bool = True,
        max_library_checks: int = 10,
    ) -> AgentResult:
        """Discover books, then check selected titles through Syosset's MCP server.

        One MCP subprocess/session is reused for all lookups. Catalog errors never
        remove recommended books or get mistaken for confirmed unavailability.
        """
        result = await self.run_with_external_search(
            query=query,
            top_k=top_k,
            max_web_results=max_web_results,
            max_google_results=max_google_results,
            use_tavily=use_tavily,
        )
        if not check_library or not result.books:
            return result
        if max_library_checks < 1:
            raise ValueError("max_library_checks must be positive")

        from mcp import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client

        project_root = Path(__file__).resolve().parents[1]
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "mcp_servers.syosset_library_server"],
            cwd=str(project_root),
        )
        books = [dict(b) for b in result.books]
        checked = 0
        errors = 0

        def decode_response(response: Any) -> dict[str, Any]:
            structured = getattr(response, "structuredContent", None)
            if isinstance(structured, dict):
                # Some SDK versions wrap dict results under 'result'.
                if "status" in structured:
                    return structured
                if isinstance(structured.get("result"), dict):
                    return structured["result"]
            for item in getattr(response, "content", []) or []:
                raw = getattr(item, "text", None)
                if raw:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict):
                        return parsed
            raise ValueError("MCP returned no catalog JSON object")

        def mark_error(book: dict[str, Any], message: str) -> None:
            book["library"] = {
                "status": "error", "display_status": "Lookup Error",
                "error": message,
            }

        try:
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    for i, book in enumerate(books):
                        if i >= max_library_checks:
                            book["library"] = {
                                "status": "not_checked", "display_status": "Not Checked"
                            }
                            continue
                        title = str(book.get("title") or "").strip()
                        authors = book.get("authors") or []
                        author = book.get("author") or (authors[0] if isinstance(authors, list) and authors else None)
                        isbn = book.get("isbn")
                        if isinstance(isbn, list):
                            isbn = isbn[0] if isbn else None
                        if not isbn:
                            identifiers = book.get("industry_identifiers") or book.get("industryIdentifiers") or []
                            if isinstance(identifiers, list):
                                isbn = next((x.get("identifier") for x in identifiers if isinstance(x, dict) and x.get("identifier")), None)
                        if not title:
                            mark_error(book, "Missing title")
                            errors += 1
                            continue
                        try:
                            arguments: dict[str, Any] = {"title": title, "max_pages": 3}
                            if author:
                                arguments["author"] = str(author)
                            if isbn:
                                arguments["isbn"] = str(isbn)
                            response = await asyncio.wait_for(
                                session.call_tool("check_availability", arguments=arguments),
                                timeout=85,
                            )
                            if getattr(response, "isError", False):
                                raise RuntimeError("MCP tool reported an error")
                            catalog = decode_response(response)
                            status = catalog.get("status", "error")
                            matches = catalog.get("matches") or []
                            # Do not assert availability for ambiguous records.
                            best = matches[0] if status == "matched" and len(matches) == 1 else {}
                            if status == "matched":
                                label = "Available" if catalog.get("any_available") else (
                                    "Unavailable" if catalog.get("availability") == "Not currently available" else "Unknown"
                                )
                            elif status == "not_found":
                                label = "Not Found"
                            elif status == "ambiguous":
                                label = "Ambiguous Match"
                            else:
                                label = "Lookup Error"
                            book["library"] = {
                                "status": status,
                                "display_status": label,
                                "availability": catalog.get("availability"),
                                "location": best.get("location"),
                                "call_number": best.get("call_number"),
                                "bib_id": best.get("bib_id"),
                                "matches": matches,
                                "error": catalog.get("error"),
                            }
                            checked += 1
                            if label == "Lookup Error":
                                errors += 1
                        except Exception as exc:
                            mark_error(book, f"{type(exc).__name__}: {exc}")
                            errors += 1
                        if i + 1 < min(len(books), max_library_checks):
                            await asyncio.sleep(0.3)
        except Exception as exc:
            # MCP startup/connection failed: keep all recommendations visible.
            for book in books:
                if "library" not in book:
                    mark_error(book, f"MCP connection failed: {type(exc).__name__}: {exc}")
                    errors += 1
        return result.model_copy(update={
            "books": books,
            "library_checked_count": checked,
            "library_error_count": errors,
        })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run the toddler book finder agent")
    parser.add_argument("query")
    parser.add_argument("--top-k", type=int, default=20)
    parser.add_argument("--external", action="store_true", help="Use Google Books and optionally Tavily")
    parser.add_argument("--max-web-results", type=int, default=10)
    parser.add_argument("--max-google-results", type=int, default=30)
    parser.add_argument("--no-tavily", action="store_true", help="Test Google Books discovery alone")
    args = parser.parse_args()
    agent = BookAgent()
    if args.external:
        result = asyncio.run(agent.run_with_external_search(
            args.query, top_k=args.top_k, max_web_results=args.max_web_results,
            max_google_results=args.max_google_results, use_tavily=not args.no_tavily,
        ))
    else:
        result = agent.run(args.query, top_k=args.top_k)
    print(json.dumps(result.model_dump(), ensure_ascii=False, indent=2))
