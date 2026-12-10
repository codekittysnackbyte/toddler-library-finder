#!/usr/bin/env python3
"""Import Qwen-approved Google Books matches into a separate SQLite enrichment table.

Dry run by default. --apply backs up the DB and commits validated matches.
No external API requests; source book records are never modified.
"""
import argparse
import csv
import json
import shutil
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db', default='data/books.db')
    p.add_argument('--results', default='data/enrichment_pilot/matching_results.csv')
    p.add_argument('--candidates', default='data/enrichment_pilot/google_candidates.json')
    p.add_argument('--apply', action='store_true', help='Back up DB and write accepted matches')
    p.add_argument('--replace', action='store_true', help='Update existing enrichment rows (requires --apply)')
    args = p.parse_args()
    db, results_path, candidates_path = map(Path, (args.db, args.results, args.candidates))
    for path in (db, results_path, candidates_path):
        if not path.is_file():
            p.error(f'Missing file: {path}')
    if args.replace and not args.apply:
        p.error('--replace requires --apply')

    with results_path.open(encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    with candidates_path.open(encoding='utf-8-sig') as f:
        candidates = json.load(f)

    accepted = {}
    skipped = Counter()
    for row in rows:
        if row.get('decision') != 'same_work' or row.get('error', '').strip():
            skipped[row.get('decision') or 'other'] += 1
            continue
        try:
            book_id = int(row['book_id'])
        except (ValueError, KeyError) as exc:
            raise ValueError(f'Invalid book_id in matching results: {row!r}') from exc
        volume_id = row.get('selected_volume_id', '').strip()
        matches = [c for c in candidates.get(str(book_id), []) if c.get('volume_id') == volume_id]
        if not volume_id or len(matches) != 1:
            raise ValueError(f'Book {book_id}: selected volume ID missing or not unique in candidates')
        if book_id in accepted and accepted[book_id][0] != volume_id:
            raise ValueError(f'Book {book_id}: conflicting selected volume IDs')
        accepted[book_id] = (volume_id, row, matches[0])

    # Check source book IDs before making any changes.
    con = sqlite3.connect(f'file:{db.resolve()}?mode=ro', uri=True)
    try:
        columns = {x[1] for x in con.execute('PRAGMA table_info(books)')}
        if not {'id', 'title', 'author'} <= columns:
            raise ValueError('Expected books table with id, title, author columns')
        source = {int(x[0]): (x[1], x[2]) for x in con.execute('SELECT id, title, author FROM books')}
        existing = set()
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='google_books_enrichment'").fetchone():
            existing = {x[0] for x in con.execute('SELECT book_id FROM google_books_enrichment')}
    finally:
        con.close()

    for book_id, (_, row, _) in accepted.items():
        if book_id not in source:
            raise ValueError(f'Book ID {book_id} does not exist in books table')
        # Guard against applying results to a different books.db.
        if (source[book_id][0] or '').strip() != (row['local_title'] or '').strip() or \
           (source[book_id][1] or '').strip() != (row['local_author'] or '').strip():
            raise ValueError(f'Book {book_id}: local title/author differs from database; refusing to apply')

    to_write = {k: v for k, v in accepted.items() if args.replace or k not in existing}
    print(f'Input records: {len(rows)}; accepted same_work: {len(accepted)}')
    print(f'Skipped decisions: {dict(skipped)}')
    print(f'Existing enrichment records: {len(existing)}; rows to write: {len(to_write)}')
    for book_id, (volume_id, row, c) in list(to_write.items())[:8]:
        print(f'  {book_id}: {row["local_title"]} -> {c.get("title")} [{volume_id}]')
    if not args.apply:
        print('DRY RUN ONLY: no database changes. Add --apply to commit.')
        return

    backup = db.with_name(f'{db.stem}.backup-{datetime.now().strftime("%Y%m%d-%H%M%S")}{db.suffix}')
    # SQLite online backup is safe for WAL-mode databases.
    src = sqlite3.connect(f'file:{db.resolve()}?mode=ro', uri=True)
    dst = sqlite3.connect(backup)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    print(f'Backup created: {backup}')

    con = sqlite3.connect(db)
    try:
        with con:
            con.execute('''CREATE TABLE IF NOT EXISTS google_books_enrichment (
                book_id INTEGER PRIMARY KEY REFERENCES books(id),
                google_volume_id TEXT NOT NULL,
                matched_title TEXT,
                matched_authors TEXT,
                description TEXT,
                publisher TEXT,
                published_date TEXT,
                page_count INTEGER,
                language TEXT,
                isbn_10 TEXT,
                isbn_13 TEXT,
                categories_json TEXT,
                info_link TEXT,
                match_status TEXT NOT NULL,
                matching_model TEXT,
                match_reason TEXT,
                imported_at_utc TEXT NOT NULL
            )''')
            for book_id, (volume_id, row, c) in to_write.items():
                ids = {v.get('type'): v.get('identifier') for v in c.get('industryIdentifiers', [])}
                vals = (book_id, volume_id, c.get('title'), json.dumps(c.get('authors') or [], ensure_ascii=False),
                        c.get('description'), c.get('publisher'), c.get('publishedDate'), c.get('pageCount'),
                        c.get('language'), ids.get('ISBN_10'), ids.get('ISBN_13'),
                        json.dumps(c.get('categories') or [], ensure_ascii=False), c.get('infoLink'),
                        'same_work_unverified', row.get('model'), row.get('reason'),
                        datetime.now(timezone.utc).isoformat())
                con.execute('''INSERT INTO google_books_enrichment (
                    book_id, google_volume_id, matched_title, matched_authors, description,
                    publisher, published_date, page_count, language, isbn_10, isbn_13,
                    categories_json, info_link, match_status, matching_model, match_reason,
                    imported_at_utc
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(book_id) DO UPDATE SET
                    google_volume_id=excluded.google_volume_id, matched_title=excluded.matched_title,
                    matched_authors=excluded.matched_authors, description=excluded.description,
                    publisher=excluded.publisher, published_date=excluded.published_date,
                    page_count=excluded.page_count, language=excluded.language,
                    isbn_10=excluded.isbn_10, isbn_13=excluded.isbn_13,
                    categories_json=excluded.categories_json, info_link=excluded.info_link,
                    match_status=excluded.match_status, matching_model=excluded.matching_model,
                    match_reason=excluded.match_reason, imported_at_utc=excluded.imported_at_utc''', vals)
    finally:
        con.close()
    print(f'Applied {len(to_write)} enrichment records. Original books table unchanged.')


if __name__ == '__main__':
    main()
