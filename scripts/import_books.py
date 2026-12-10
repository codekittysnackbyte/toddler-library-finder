
import argparse
import json
import sqlite3
import sys
import unicodedata
from pathlib import Path


# ==========================================
# 1. FILE PATHS
# ==========================================

ROOT = Path(__file__).resolve().parents[1]

DEFAULT_JSON_PATH = ROOT / "data" / "extracted_books.json"
DB_PATH = ROOT / "data" / "books.db"


# ==========================================
# 2. NORMALIZE TEXT FOR DEDUPLICATION
# ==========================================

def normalize_text(text):
    """Normalize whitespace and Unicode for matching."""
    return " ".join(
        unicodedata.normalize("NFKC", text)
        .casefold()
        .split()
    )


# ==========================================
# 3. CREATE SQLITE TABLES
# ==========================================

def create_tables(conn):

    conn.execute("""
        CREATE TABLE IF NOT EXISTS books (
            id INTEGER PRIMARY KEY AUTOINCREMENT,

            title TEXT NOT NULL,
            author TEXT NOT NULL,

            title_key TEXT NOT NULL,
            author_key TEXT NOT NULL,

            isbn TEXT,
            description TEXT,

            age_min INTEGER,
            age_max INTEGER,

            UNIQUE(title_key, author_key)
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS book_sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,

            book_id INTEGER NOT NULL,

            topic TEXT NOT NULL,
            source_pdf TEXT NOT NULL,
            source_page INTEGER NOT NULL,

            FOREIGN KEY (book_id)
                REFERENCES books(id),

            UNIQUE(
                book_id,
                topic,
                source_pdf,
                source_page
            )
        )
    """)


# ==========================================
# 4. VALIDATE JSON RECORD
# ==========================================

def validate_record(record, index):

    if not isinstance(record, dict):
        raise ValueError(
            f"Record {index} is not a JSON object."
        )

    required_fields = [
        "title",
        "author",
        "topic",
        "source_pdf"
    ]

    for field in required_fields:

        value = record.get(field)

        if not isinstance(value, str) or not value.strip():
            raise ValueError(
                f"Record {index}: missing or invalid '{field}'"
            )

    page = record.get("source_page")

    if type(page) is not int or page < 1:
        raise ValueError(
            f"Record {index}: invalid source_page"
        )


# ==========================================
# 5. IMPORT BOOKS
# ==========================================

def import_books(conn, records):

    print("\nStarting book import...")

    for index, record in enumerate(records, start=1):

        validate_record(record, index)

        title = record["title"].strip()
        author = record["author"].strip()
        topic = record["topic"].strip()
        source_pdf = record["source_pdf"].strip()
        source_page = record["source_page"]

        title_key = normalize_text(title)
        author_key = normalize_text(author)

        # Insert book unless it already exists.
        conn.execute("""
            INSERT OR IGNORE INTO books (
                title,
                author,
                title_key,
                author_key
            )
            VALUES (?, ?, ?, ?)
        """, (
            title,
            author,
            title_key,
            author_key
        ))

        # Retrieve the book's ID.
        result = conn.execute("""
            SELECT id
            FROM books
            WHERE title_key = ?
              AND author_key = ?
        """, (
            title_key,
            author_key
        )).fetchone()

        if result is None:
            raise RuntimeError(
                f"Could not find inserted book: {title}"
            )

        book_id = result[0]

        # Link book to its curriculum source.
        conn.execute("""
            INSERT OR IGNORE INTO book_sources (
                book_id,
                topic,
                source_pdf,
                source_page
            )
            VALUES (?, ?, ?, ?)
        """, (
            book_id,
            topic,
            source_pdf,
            source_page
        ))

        if index % 20 == 0:
            print(
                f"Processed {index}/{len(records)} records..."
            )

    print("Book import processing completed.")


# ==========================================
# 6. VERIFY DATABASE
# ==========================================

def verify_database(conn):

    book_count = conn.execute("""
        SELECT COUNT(*) FROM books
    """).fetchone()[0]

    source_count = conn.execute("""
        SELECT COUNT(*) FROM book_sources
    """).fetchone()[0]

    topic_count = conn.execute("""
        SELECT COUNT(DISTINCT topic)
        FROM book_sources
    """).fetchone()[0]

    print("\n========== DATABASE SUMMARY ==========")

    print(f"Unique books: {book_count}")
    print(f"Curriculum references: {source_count}")
    print(f"Topics: {topic_count}")

    print("\n========== BOOKS BY TOPIC ==========")

    rows = conn.execute("""
        SELECT
            topic,
            COUNT(*) AS total
        FROM book_sources
        GROUP BY topic
        ORDER BY topic
    """).fetchall()

    for topic, count in rows:
        print(f"{topic}: {count}")

    print("\n========== FIRST 10 BOOKS ==========")

    rows = conn.execute("""
        SELECT id, title, author
        FROM books
        ORDER BY id
        LIMIT 10
    """).fetchall()

    for book_id, title, author in rows:
        print(f"{book_id}. {title} — {author}")


# ==========================================
# 7. MAIN FUNCTION
# ==========================================

def main():

    parser = argparse.ArgumentParser(
        description="Import preschool curriculum books into SQLite."
    )

    parser.add_argument(
        "--input",
        type=Path,
        default=DEFAULT_JSON_PATH,
        help="Path to extracted books JSON file"
    )

    args = parser.parse_args()

    json_path = args.input.resolve()

    print("===================================")
    print("TODDLER LIBRARY FINDER")
    print("SQLite Database Import")
    print("===================================")

    print(f"\nProject folder: {ROOT}")
    print(f"JSON input: {json_path}")
    print(f"SQLite output: {DB_PATH}")

    # Check input file.
    if not json_path.is_file():
        raise FileNotFoundError(
            f"JSON file not found: {json_path}"
        )

    # Load JSON.
    print("\nReading JSON file...")

    with json_path.open("r", encoding="utf-8") as file:
        records = json.load(file)

    if not isinstance(records, list):
        raise ValueError(
            "The JSON root must be a list of book records."
        )

    print(f"Loaded {len(records)} JSON records.")

    # Validate all records before creating the database.
    print("Validating records...")

    for index, record in enumerate(records, start=1):
        validate_record(record, index)

    print("All records passed structural validation.")

    # Create data directory if needed.
    DB_PATH.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    # Connect to SQLite.
    print("\nConnecting to SQLite...")

    with sqlite3.connect(DB_PATH) as conn:

        conn.execute("PRAGMA foreign_keys = ON")

        # Commit only if the import succeeds.
        with conn:
            create_tables(conn)
            print("Database tables are ready.")

            import_books(conn, records)

        print("\nDatabase changes committed successfully.")

        verify_database(conn)

    print("\n===================================")
    print("IMPORT SUCCESSFUL")
    print("===================================")

    print(f"\nDatabase created/updated at:\n{DB_PATH}")


# ==========================================
# 8. RUN SCRIPT
# ==========================================

if __name__ == "__main__":

    try:
        main()

    except Exception as error:
        print(
            f"\nERROR: {error}",
            file=sys.stderr
        )
        sys.exit(1)
