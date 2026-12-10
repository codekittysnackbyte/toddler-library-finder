"""Read-only semantic book retrieval for Toddler Library Finder.

From the project root:
    from retrieval.retriever import BookRetriever
    books = BookRetriever().search('friendship and sharing', top_k=10)

Uses existing ChromaDB vectors and SQLite metadata. Does not rebuild the index.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import chromadb
from sentence_transformers import SentenceTransformer

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DB_PATH = PROJECT_ROOT / "data" / "books.db"
CHROMA_PATH = PROJECT_ROOT / "data" / "chroma"
COLLECTION_NAME = "toddler_books"
MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"


class BookRetriever:
    """Search the local vector index and enrich hits from SQLite."""

    def __init__(
        self,
        db_path: str | Path = DB_PATH,
        chroma_path: str | Path = CHROMA_PATH,
        collection_name: str = COLLECTION_NAME,
        model_name: str = MODEL_NAME,
    ) -> None:
        self.db_path = Path(db_path).expanduser().resolve()
        self.chroma_path = Path(chroma_path).expanduser().resolve()
        if not self.db_path.is_file():
            raise FileNotFoundError(f"SQLite database missing: {self.db_path}")
        if not self.chroma_path.is_dir():
            raise FileNotFoundError(f"Chroma index missing: {self.chroma_path}")

        client = chromadb.PersistentClient(path=str(self.chroma_path))
        self.collection = client.get_collection(collection_name)
        if self.collection.count() == 0:
            raise RuntimeError(f"Chroma collection {collection_name!r} is empty")
        self.model = SentenceTransformer(model_name)

    def search(self, query: str, top_k: int = 10) -> list[dict[str, Any]]:
        """Return books in Chroma similarity order; lower cosine distance is better.

        All returned descriptions and awards are sourced from SQLite; no external
        API calls are made. An absent award means 'not recorded', not 'no awards'.
        """
        query = (query or "").strip()
        if not query:
            raise ValueError("Query must not be empty")
        if not isinstance(top_k, int) or top_k < 1:
            raise ValueError("top_k must be a positive integer")

        vector = self.model.encode([query], normalize_embeddings=True)[0].tolist()
        result = self.collection.query(
            query_embeddings=[vector],
            n_results=min(top_k, self.collection.count()),
            include=["distances"],
        )
        ids = result["ids"][0]
        distances = result["distances"][0]
        if not ids:
            return []

        with sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True) as conn:
            conn.row_factory = sqlite3.Row
            output: list[dict[str, Any]] = []
            for book_id, distance in zip(ids, distances):
                book = conn.execute(
                    "SELECT id, title, author, description, age_min, age_max "
                    "FROM books WHERE id = ?", (int(book_id),)
                ).fetchone()
                if book is None:
                    continue

                sources = conn.execute(
                    "SELECT DISTINCT topic, source_pdf, source_page FROM book_sources "
                    "WHERE book_id = ? ORDER BY source_pdf, source_page, topic",
                    (book["id"],),
                ).fetchall()
                enrichment = conn.execute(
                    "SELECT google_volume_id, description, info_link, "
                    "matched_title, matched_authors, categories_json "
                    "FROM google_books_enrichment WHERE book_id = ?",
                    (book["id"],),
                ).fetchone()
                metadata = conn.execute(
                    "SELECT provider, description FROM book_metadata WHERE book_id = ?",
                    (book["id"],),
                ).fetchone()
                awards = conn.execute(
                    "SELECT a.display_name, ba.award_key, ba.recognition_year, "
                    "ba.recognition_type FROM book_awards AS ba "
                    "LEFT JOIN awards AS a ON a.award_key = ba.award_key "
                    "WHERE ba.book_id = ? "
                    "ORDER BY a.display_name, ba.recognition_year, ba.recognition_type",
                    (book["id"],),
                ).fetchall()

                unique_awards = []
                seen_awards = set()
                for award in awards:
                    key = (award["award_key"], award["recognition_year"], award["recognition_type"])
                    if key in seen_awards:
                        continue
                    seen_awards.add(key)
                    unique_awards.append({
                        "name": award["display_name"] or award["award_key"],
                        "award_key": award["award_key"],
                        "year": award["recognition_year"],
                        "recognition_type": award["recognition_type"],
                    })

                categories = []
                if enrichment and enrichment["categories_json"]:
                    try:
                        parsed = json.loads(enrichment["categories_json"])
                        if isinstance(parsed, list):
                            categories = [str(item) for item in parsed]
                    except (ValueError, TypeError):
                        pass

                output.append({
                    "book_id": book["id"],
                    "title": book["title"],
                    "author": book["author"],
                    "cosine_distance": float(distance),
                    "age_min": book["age_min"],
                    "age_max": book["age_max"],
                    "topics": sorted({s["topic"] for s in sources if s["topic"]}),
                    "sources": [dict(s) for s in sources],
                    "awards": unique_awards,
                    "descriptions": {
                        "catalog": book["description"],
                        "additional": (
                            {"provider": metadata["provider"], "text": metadata["description"]}
                            if metadata and metadata["description"] and metadata["description"] != book["description"]
                            else None
                        ),
                        "google_books": enrichment["description"] if enrichment else None,
                    },
                    "google_books": {
                        "enriched": enrichment is not None,
                        "volume_id": enrichment["google_volume_id"] if enrichment else None,
                        "info_link": enrichment["info_link"] if enrichment else None,
                        "matched_title": enrichment["matched_title"] if enrichment else None,
                        "matched_authors": enrichment["matched_authors"] if enrichment else None,
                        "categories": categories,
                    },
                })
            return output


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Test local toddler-book retrieval")
    parser.add_argument("query", help="Natural-language search query")
    parser.add_argument("--top-k", type=int, default=10)
    args = parser.parse_args()
    books = BookRetriever().search(args.query, top_k=args.top_k)
    print(json.dumps(books, indent=2, ensure_ascii=False))
