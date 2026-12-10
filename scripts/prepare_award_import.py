#!/usr/bin/env python3
"""Read-only preview of matching finalized award books to curriculum SQLite books.

Run:
    python scripts/prepare_award_import.py

Inputs:
    data/books.db
    data/award_consolidation/finalized/books.json
    data/award_consolidation/finalized/book_awards.json

Outputs (new files only):
    data/award_consolidation/import_preview/import_plan.json
    data/award_consolidation/import_preview/import_report.json
    data/award_consolidation/import_preview/review_matches.csv
    data/award_consolidation/import_preview/exact_matches.csv
    data/award_consolidation/import_preview/new_books.csv

Never changes SQLite, ChromaDB, or the finalized award JSON.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import quote


def norm(value):
    text = unicodedata.normalize('NFKD', str(value or '')).casefold()
    text = ''.join(c for c in text if not unicodedata.combining(c))
    text = text.replace('&', ' and ')
    text = re.sub(r'[^\w\s]', ' ', text, flags=re.UNICODE)
    return ' '.join(text.split())


def norm_person(value):
    value = str(value or '').strip()
    if value.count(',') == 1:
        surname, given = [s.strip() for s in value.split(',', 1)]
        if surname and given:
            value = f'{given} {surname}'
    return norm(value)


def json_list(path):
    if not path.is_file():
        raise FileNotFoundError(f'Missing input: {path}')
    with path.open(encoding='utf-8') as f:
        value = json.load(f)
    if not isinstance(value, list):
        raise ValueError(f'Expected a JSON list: {path}')
    return value


def read_curriculum(db_path):
    if not db_path.is_file():
        raise FileNotFoundError(f'SQLite database not found: {db_path}')
    # SQLite URI mode=ro prevents writes, including accidental database creation.
    uri = 'file:' + quote(str(db_path.resolve()), safe='/') + '?mode=ro'
    with sqlite3.connect(uri, uri=True) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA query_only=ON')
        if conn.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise ValueError('SQLite quick_check did not pass')
        cols = {r['name'] for r in conn.execute('PRAGMA table_info(books)')}
        if not {'id', 'title', 'author'}.issubset(cols):
            raise ValueError('Existing books table must contain id, title, author')
        records = [dict(r) for r in conn.execute('SELECT id, title, author, isbn FROM books ORDER BY id')]
    if len({r['id'] for r in records}) != len(records):
        raise ValueError('Duplicate SQLite book IDs')
    return records


def write_csv(path, rows, fields):
    with path.open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def write_json(path, data):
    with path.open('w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def main():
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=root / 'data/books.db')
    parser.add_argument('--finalized-dir', type=Path, default=root / 'data/award_consolidation/finalized')
    parser.add_argument('--output-dir', type=Path, default=root / 'data/award_consolidation/import_preview')
    parser.add_argument('--review-threshold', type=float, default=0.80)
    args = parser.parse_args()
    if not 0.5 <= args.review_threshold <= 1.0:
        parser.error('--review-threshold must be between 0.5 and 1.0')

    existing = read_curriculum(args.db)
    awards = json_list(args.finalized_dir / 'books.json')
    recognitions = json_list(args.finalized_dir / 'book_awards.json')
    award_ids = [a.get('book_id') for a in awards]
    if any(not x for x in award_ids) or len(set(award_ids)) != len(award_ids):
        raise ValueError('Finalized books have missing or duplicate book_id values')
    if any(r.get('book_id') not in set(award_ids) for r in recognitions):
        raise ValueError('Award recognition references an unknown finalized book')
    if len({r.get('record_id') for r in recognitions}) != len(recognitions):
        raise ValueError('Award recognition record IDs are not unique')

    by_title = defaultdict(list)
    for item in existing:
        item['_title'] = norm(item['title'])
        item['_author'] = norm_person(item['author'])
        by_title[item['_title']].append(item)

    plan, exact_csv, review_csv, new_csv = [], [], [], []
    counts = Counter()
    used_exact_db_ids = defaultdict(list)
    for book in awards:
        bid = book['book_id']
        title = str(book.get('title') or '')
        author = str(book.get('author') or '')
        title_variants = {norm(t) for t in ([title] + (book.get('title_variants') or [])) if norm(t)}
        author_variants = {norm_person(a) for a in ([author] + (book.get('author_variants') or [])) if norm_person(a)}
        if not title_variants:
            raise ValueError(f'{bid}: no usable title')
        same_title = {r['id']: r for t in title_variants for r in by_title.get(t, [])}
        strong = [r for r in same_title.values() if r['_author'] and r['_author'] in author_variants]
        if len(strong) == 1:
            candidate = strong[0]
            status = 'exact_match'
            matches = [{'sqlite_book_id': candidate['id'], 'title': candidate['title'],
                        'author': candidate['author'], 'similarity': 1.0,
                        'reason': 'Exact normalized title and author variant'}]
            used_exact_db_ids[candidate['id']].append(bid)
        else:
            # Same title with conflicting/missing author always needs human review.
            candidates = []
            for row in existing:
                similarity = max(SequenceMatcher(None, t, row['_title']).ratio() for t in title_variants)
                shared_author = bool(row['_author'] and row['_author'] in author_variants)
                if row['id'] in same_title or (similarity >= args.review_threshold and shared_author):
                    candidates.append({
                        'sqlite_book_id': row['id'], 'title': row['title'], 'author': row['author'],
                        'similarity': round(similarity, 3),
                        'reason': ('Same normalized title, author not confirmed' if row['id'] in same_title
                                   else 'Similar title and matching author'),
                    })
            candidates.sort(key=lambda c: (-c['similarity'], c['sqlite_book_id']))
            matches = candidates[:10]
            status = 'review' if candidates or len(strong) > 1 else 'new_book'
            if len(strong) > 1:
                matches = [{'sqlite_book_id': r['id'], 'title': r['title'], 'author': r['author'],
                            'similarity': 1.0, 'reason': 'Multiple exact title-author matches'} for r in strong]
        counts[status] += 1
        entry = {
            'award_book_id': bid, 'award_title': title, 'award_author': author,
            'status': status, 'candidate_matches': matches,
            'award_source_count': len(book.get('source_awards') or []),
            'source_record_ids': book.get('source_record_ids') or [],
        }
        plan.append(entry)
        if status == 'exact_match':
            exact_csv.append({'award_book_id': bid, 'award_title': title, 'award_author': author,
                              'sqlite_book_id': matches[0]['sqlite_book_id'],
                              'sqlite_title': matches[0]['title'], 'sqlite_author': matches[0]['author']})
        elif status == 'review':
            for m in matches:
                review_csv.append({'award_book_id': bid, 'award_title': title, 'award_author': author,
                                   'sqlite_book_id': m['sqlite_book_id'], 'sqlite_title': m['title'],
                                   'sqlite_author': m['author'], 'similarity': m['similarity'],
                                   'reason': m['reason'], 'review_decision': '', 'review_notes': ''})
        else:
            new_csv.append({'award_book_id': bid, 'award_title': title, 'award_author': author})

    # Guard against a many-to-one automatic match: never silently collapse two
    # finalized award works onto the same curriculum book.
    conflicts = {k: v for k, v in used_exact_db_ids.items() if len(v) > 1}
    if conflicts:
        for entry in plan:
            if entry['status'] == 'exact_match' and entry['candidate_matches'][0]['sqlite_book_id'] in conflicts:
                entry['status'] = 'review'
                m = entry['candidate_matches'][0]
                review_csv.append({'award_book_id': entry['award_book_id'],
                                   'award_title': entry['award_title'], 'award_author': entry['award_author'],
                                   'sqlite_book_id': m['sqlite_book_id'], 'sqlite_title': m['title'],
                                   'sqlite_author': m['author'], 'similarity': 1.0,
                                   'reason': 'Several award works match the same curriculum book',
                                   'review_decision': '', 'review_notes': ''})
        exact_csv = [r for r in exact_csv if r['sqlite_book_id'] not in conflicts]
        counts = Counter(e['status'] for e in plan)

    if sum(counts.values()) != len(awards):
        raise AssertionError('Every award book must have exactly one classification')
    report = {
        'sqlite_books': len(existing), 'finalized_award_books': len(awards),
        'award_recognitions_preserved_in_input': len(recognitions),
        'exact_matches': counts['exact_match'],
        'books_needing_review': counts['review'],
        'likely_new_books': counts['new_book'],
        'review_candidate_pairs': len(review_csv),
        'many_to_one_exact_conflicts': len(conflicts),
        'projected_total_if_all_review_books_are_new': len(existing) + counts['new_book'] + counts['review'],
        'notes': [
            'Projected total is an upper-bound scenario, not the final catalog count.',
            'Exact matches use normalized title and author; edition/ISBN verification remains necessary.',
            'Same-title records without matching author are reviewed, never automatically matched.',
            'Fuzzy matching only proposes review candidates; it never merges.',
            'No changes made to SQLite, ChromaDB, or source JSON files.',
        ],
    }
    args.output_dir.mkdir(parents=True, exist_ok=True)
    write_json(args.output_dir / 'import_plan.json', plan)
    write_json(args.output_dir / 'import_report.json', report)
    write_csv(args.output_dir / 'exact_matches.csv', exact_csv,
              ['award_book_id', 'award_title', 'award_author', 'sqlite_book_id', 'sqlite_title', 'sqlite_author'])
    write_csv(args.output_dir / 'review_matches.csv', review_csv,
              ['award_book_id', 'award_title', 'award_author', 'sqlite_book_id', 'sqlite_title',
               'sqlite_author', 'similarity', 'reason', 'review_decision', 'review_notes'])
    write_csv(args.output_dir / 'new_books.csv', new_csv,
              ['award_book_id', 'award_title', 'award_author'])
    print('AWARD IMPORT PREVIEW (READ ONLY)')
    for key in ('sqlite_books', 'finalized_award_books', 'award_recognitions_preserved_in_input',
                'exact_matches', 'books_needing_review', 'likely_new_books',
                'review_candidate_pairs', 'many_to_one_exact_conflicts'):
        print(f'{key}: {report[key]}')
    print('Outputs:', args.output_dir.resolve())


if __name__ == '__main__':
    main()
