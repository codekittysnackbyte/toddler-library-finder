"""Build a persistent Chroma vector index from the Toddler Library Finder SQLite DB.

Run from the project root:
    python scripts/build_embeddings.py
    python scripts/build_embeddings.py --rebuild

SQLite remains the source of truth. Chroma is a rebuildable search index.
"""

import argparse
import sqlite3
from collections import defaultdict
from pathlib import Path

import chromadb
from sentence_transformers import SentenceTransformer

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "data" / "books.db"
DEFAULT_CHROMA = ROOT / "data" / "chroma"
MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
COLLECTION_NAME = "toddler_books"
BATCH_SIZE = 64


def load_books(db_path: Path):
    if not db_path.is_file():
        raise FileNotFoundError(f"SQLite database not found: {db_path}")
    # Read-only connection prevents accidentally creating an empty database.
    with sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        books = conn.execute(
            "SELECT id, title, author, description, age_min, age_max "
            "FROM books ORDER BY id"
        ).fetchall()
        sources = conn.execute(
            "SELECT book_id, topic, source_pdf, source_page "
            "FROM book_sources ORDER BY book_id, topic, source_pdf, source_page"
        ).fetchall()
    grouped = defaultdict(list)
    for source in sources:
        grouped[source["book_id"]].append(dict(source))
    return books, grouped


def make_document(book, sources):
    """Embed only known facts; do not invent plot summaries or age ranges."""
    topics = sorted({s["topic"] for s in sources})
    parts = [f"Book title: {book['title']}", f"Author: {book['author']}"]
    if topics:
        parts.append("Curriculum topics: " + ", ".join(topics))
    if book["description"]:
        parts.append("Description: " + book["description"].strip())
    if book["age_min"] is not None and book["age_max"] is not None:
        parts.append(f"Suggested ages: {book['age_min']} to {book['age_max']}")
    return "\n".join(parts), topics


def main():
    parser = argparse.ArgumentParser(description="Embed SQLite books into persistent Chroma")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--chroma-dir", type=Path, default=DEFAULT_CHROMA)
    parser.add_argument("--rebuild", action="store_true", help="Replace only this Chroma collection")
    args = parser.parse_args()

    books, sources_by_book = load_books(args.db)
    if not books:
        raise SystemExit("No books in SQLite. Import books before creating embeddings.")

    client = chromadb.PersistentClient(path=str(args.chroma_dir))
    if args.rebuild:
        try:
            client.delete_collection(COLLECTION_NAME)
            print(f"Deleted existing collection: {COLLECTION_NAME}")
        except chromadb.errors.NotFoundError:
            pass

    collection = client.get_or_create_collection(
        name=COLLECTION_NAME,
        metadata={"hnsw:space": "cosine"},
    )
    print(f"Loading local embedding model: {MODEL_NAME}")
    model = SentenceTransformer(MODEL_NAME)

    for start in range(0, len(books), BATCH_SIZE):
        batch = books[start : start + BATCH_SIZE]
        ids, documents, metadatas = [], [], []
        for book in batch:
            doc, topics = make_document(book, sources_by_book[book["id"]])
            ids.append(str(book["id"]))
            documents.append(doc)
            metadatas.append({
                "book_id": book["id"],
                "title": book["title"],
                "author": book["author"],
                "topics": ", ".join(topics),
            })
        vectors = model.encode(documents, batch_size=32, normalize_embeddings=True)
        collection.upsert(
            ids=ids,
            documents=documents,
            metadatas=metadatas,
            embeddings=vectors.tolist(),
        )
        print(f"Indexed {min(start + len(batch), len(books))}/{len(books)} books")

    print(f"\nFinished. Chroma collection: {COLLECTION_NAME}")
    print(f"Vectors stored: {collection.count()}")
    print(f"Chroma directory: {args.chroma_dir}")
    print("Tip: use --rebuild after removing books from SQLite to clear stale vectors.")


if __name__ == "__main__":
    main()
