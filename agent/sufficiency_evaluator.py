"""Evaluate whether local RAG results can satisfy a toddler-book request.

Run from project root:
    python -m agent.sufficiency_evaluator "five award-winning books about friendship"

This module does not perform web search or change SQLite/ChromaDB.
"""

from __future__ import annotations

import argparse
import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from llm.ollama_client import OllamaClient


class ModelAssessment(BaseModel):
    """Qwen's assessment of relevance and evidence, not the final policy decision."""

    sufficient: bool
    reason: str
    relevant_book_ids: list[int] = Field(default_factory=list)
    missing_requirements: list[str] = Field(default_factory=list)


class SufficiencyDecision(BaseModel):
    sufficient: bool
    reason: str
    relevant_book_ids: list[int] = Field(default_factory=list)
    missing_requirements: list[str] = Field(default_factory=list)
    requested_count: int | None = None
    retrieved_count: int
    verified_award_count: int | None = None
    needs_external_search: bool
    status: Literal["evaluated", "llm_error"] = "evaluated"


SYSTEM_PROMPT = """You evaluate whether retrieved LOCAL children's books adequately answer a user request.
Judge topical relevance using ONLY the supplied titles, descriptions, topics and awards.
Do not invent facts, awards, ages, or books. A missing award record means unverified,
not proof that the book has no award. If a requirement cannot be verified, mark
insufficient and explain the missing evidence. Return only the requested JSON schema.
List relevant_book_ids only from the supplied records. Be conservative when evidence
is sparse. Do not use outside knowledge.

Keep the reason SHORT: one or two sentences, no more than 40 words.
Do not list titles, book IDs, or awards in reason; use relevant_book_ids for selections.
Do not restate the user query or repeat evidence.
Put unmet requirements in missing_requirements, not in reason.
"""

# Only parse a clearly expressed requested quantity. Other phrasing is left to Qwen.
_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
_COUNT_PATTERN = re.compile(
    r"\b(?:recommend|suggest|find|show|give(?: me)?|list|top|want|need)\s+"
    r"(?:me\s+)?(?:the\s+)?(?P<count>\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\b"
    r"|\b(?P<count2>\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\s+"
    r"(?:(?:award[- ]winning|picture|children'?s|toddler|board|illustrated)\s+)*books\b",
    re.IGNORECASE,
)
_AWARD_PATTERN = re.compile(r"\b(?:award[- ]winning|awarded|award\s+winners?|prize[- ]winning|medal[- ]winning)\b", re.I)


def requested_book_count(query: str) -> int | None:
    match = _COUNT_PATTERN.search(query)
    if not match:
        return None
    value = (match.group("count") or match.group("count2")).lower()
    return int(value) if value.isdigit() else _NUMBER_WORDS[value]


def _book_for_model(book: dict[str, Any]) -> dict[str, Any]:
    descriptions = book.get("descriptions") or {}
    additional = descriptions.get("additional") or {}
    # Truncate long text to keep prompts manageable on a local 4B model.
    return {
        "book_id": book["book_id"],
        "title": book.get("title"),
        "author": book.get("author"),
        "topics": book.get("topics") or [],
        "awards": book.get("awards") or [],
        "catalog_description": (descriptions.get("catalog") or "")[:650],
        "additional_description": (additional.get("text") or "")[:400],
        "google_books_description": (descriptions.get("google_books") or "")[:650],
        "age_min": book.get("age_min"),
        "age_max": book.get("age_max"),
    }


def _short_reason(reason: str, max_words: int = 40) -> str:
    """Enforce a compact user-facing reason even if Qwen ignores the prompt."""
    text = " ".join((reason or "").split())
    if not text:
        return "Qwen did not provide an explanation."
    words = text.split()
    if len(words) <= max_words:
        return text
    # Prefer a complete sentence within the limit, if one is available.
    prefix = " ".join(words[:max_words])
    endings = list(re.finditer(r"[.!?](?=\s|$)", prefix))
    if endings:
        return prefix[:endings[-1].end()]
    return prefix.rstrip(",;: ") + "…"


class SufficiencyEvaluator:
    """Combine Qwen relevance assessment with verifiable minimum requirements."""

    def __init__(self, llm: OllamaClient | None = None) -> None:
        self.llm = llm or OllamaClient()

    def evaluate(self, query: str, books: list[dict[str, Any]]) -> SufficiencyDecision:
        query = (query or "").strip()
        if not query:
            raise ValueError("Query must not be empty")

        count = requested_book_count(query)
        requires_awards = bool(_AWARD_PATTERN.search(query))
        available = {int(b["book_id"]): b for b in books}

        if not books:
            return SufficiencyDecision(
                sufficient=False,
                reason="Local retrieval returned no books.",
                missing_requirements=["Relevant books from the local catalog"],
                requested_count=count,
                retrieved_count=0,
                verified_award_count=0 if requires_awards else None,
                needs_external_search=True,
            )

        prompt = json.dumps({
            "user_query": query,
            "requested_book_count": count,
            "requires_verified_book_awards": requires_awards,
            "retrieved_books": [_book_for_model(b) for b in books[:30]],
        }, ensure_ascii=False)

        try:
            assessment = self.llm.generate_structured(
                system_prompt=SYSTEM_PROMPT,
                user_prompt=prompt,
                response_model=ModelAssessment,
            )
        except Exception as exc:
            # Never claim local results are sufficient when evaluation failed.
            return SufficiencyDecision(
                sufficient=False,
                reason=f"Qwen evaluation failed ({type(exc).__name__}).",
                missing_requirements=["Successful local relevance evaluation"],
                requested_count=count,
                retrieved_count=len(books),
                verified_award_count=(sum(bool(b.get("awards")) for b in books) if requires_awards else None),
                needs_external_search=False,  # An LLM outage is not a reason to spend external API quota.
                status="llm_error",
            )

        relevant_ids = list(dict.fromkeys(
            int(book_id) for book_id in assessment.relevant_book_ids
            if book_id in available
        ))
        relevant_books = [available[book_id] for book_id in relevant_ids]
        verified_award_count = (
            sum(bool(b.get("awards")) for b in relevant_books) if requires_awards else None
        )
        missing = list(assessment.missing_requirements)
        sufficient = assessment.sufficient

        if count is not None and len(relevant_books) < count:
            sufficient = False
            missing.append(f"Need {count} relevant books; only {len(relevant_books)} verified as relevant")
        if requires_awards and not relevant_books:
            sufficient = False
        if requires_awards and count is not None and verified_award_count < count:
            sufficient = False
            missing.append(
                f"Need {count} relevant books with recorded awards; found {verified_award_count}"
            )
        if requires_awards and count is None and verified_award_count == 0:
            sufficient = False
            missing.append("No relevant books have verified award records")

        missing = list(dict.fromkeys(missing))
        return SufficiencyDecision(
            sufficient=sufficient,
            reason=_short_reason(assessment.reason) + (" Deterministic checks found unmet requirements." if missing and assessment.sufficient else ""),
            relevant_book_ids=relevant_ids,
            missing_requirements=missing,
            requested_count=count,
            retrieved_count=len(books),
            verified_award_count=verified_award_count,
            needs_external_search=not sufficient,
        )


if __name__ == "__main__":
    from retrieval.retriever import BookRetriever

    parser = argparse.ArgumentParser(description="Test local RAG sufficiency evaluation")
    parser.add_argument("query", help="A toddler-book recommendation request")
    parser.add_argument("--top-k", type=int, default=20)
    args = parser.parse_args()

    books = BookRetriever().search(args.query, top_k=args.top_k)
    decision = SufficiencyEvaluator().evaluate(args.query, books)
    print(json.dumps(decision.model_dump(), ensure_ascii=False, indent=2))
