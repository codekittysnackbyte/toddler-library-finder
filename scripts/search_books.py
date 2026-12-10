print("SEARCH SCRIPT STARTED", flush=True)
import argparse
import sqlite3
from pathlib import Path

import chromadb
from sentence_transformers import SentenceTransformer

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data" / "books.db"
CHROMA_PATH = ROOT / "data" / "chroma"

MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
COLLECTION_NAME = "toddler_books"


def search_books(query, top_k=10):
    # 1. Load the same embedding model used during indexing
    print("Loading embedding model...", flush=True)
    model = SentenceTransformer(MODEL_NAME)

    # 2. Open the existing Chroma vector database
    client = chromadb.PersistentClient(path=str(CHROMA_PATH))
    collection = client.get_collection(COLLECTION_NAME)

    if collection.count() == 0:
        print("Chroma collection is empty.")
        return

    # 3. Convert the search query into a vector
    query_embedding = model.encode(
        [query],
        normalize_embeddings=True,
    )[0].tolist()

    # 4. Search for the most similar book vectors
    results = collection.query(
        query_embeddings=[query_embedding],
        n_results=min(top_k, collection.count()),
        include=["documents", "distances", "metadatas"],
    )

    # 5. Retrieve original book details from SQLite
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row

    print(f"\nSearch: {query}")
    print("=" * 65)

    try:
        for rank, (book_id, distance) in enumerate(
            zip(results["ids"][0], results["distances"][0]),
            start=1,
        ):
            # Assumes Chroma IDs are SQLite book IDs
            book = connection.execute(
                """
                SELECT id, title, author, description,
                       age_min, age_max
                FROM books
                WHERE id = ?
                """,
                (int(book_id),),
            ).fetchone()

            if book is None:
                print(f"{rank}. Missing SQLite book: {book_id}")
                continue

            sources = connection.execute(
                """
                SELECT DISTINCT topic
                FROM book_sources
                WHERE book_id = ?
                ORDER BY topic
                """,
                (book["id"],),
            ).fetchall()

            topics = ", ".join(row["topic"] for row in sources)

            print(f"\n{rank}. {book['title']}")
            print(f"   Author: {book['author']}")
            print(f"   Topics: {topics}")
            print(f"   Chroma distance: {distance:.4f}")

            if book["description"]:
                print(f"   Description: {book['description']}")

            if book["age_min"] is not None:
                print(
                    f"   Age range: "
                    f"{book['age_min']}–{book['age_max']}"
                )
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser(
        description="Semantic book search using Chroma."
    )
    parser.add_argument(
        "--query",
        required=True,
        help="Natural-language search query",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=10,
        help="Number of results to return",
    )

    args = parser.parse_args()

    if args.top_k < 1:
        parser.error("--top-k must be at least 1")

    search_books(args.query, args.top_k)


if __name__ == "__main__":
    main()
