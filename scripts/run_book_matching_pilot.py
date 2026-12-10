#!/usr/bin/env python3
"""Google Books matching: fast exact title/author first, Qwen for ambiguous books.

Run from your project root with its virtual environment active:
    python scripts/run_book_matching_pilot.py --limit 50
"""
import argparse
import csv
import json
import os
import random
import re
import unicodedata
import sqlite3
import time
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from pathlib import Path

import requests
from ollama import chat
from pydantic import BaseModel, Field
from typing import Literal

MODEL = 'qwen3:4b-instruct-2507-q8_0'
GOOGLE_URL = 'https://www.googleapis.com/books/v1/volumes'

class MatchDecision(BaseModel):
    decision: Literal['same_work', 'no_match', 'uncertain']
    selected_volume_id: str | None = None
    reason: str = Field(description='Short evidence-based explanation')


def fetch_candidates(session, title, author, api_key=None):
    queries = [f'intitle:"{title}" inauthor:"{author}"'] if author else []
    queries.append(f'intitle:"{title}"')
    results = []
    seen = set()
    for query in queries:
        params = {'q': query, 'maxResults': 10, 'printType': 'books'}
        if api_key:
            params['key'] = api_key
        for attempt in range(5):
            response = session.get(GOOGLE_URL, params=params, timeout=25)
            if response.status_code not in (429, 500, 502, 503, 504):
                if not response.ok:
                    raise RuntimeError(f'Google Books HTTP {response.status_code}: {response.text[:350]}')
                break
            if attempt == 4:
                raise RuntimeError(f'Google Books HTTP {response.status_code} after retries: {response.text[:350]}')
            retry_after = response.headers.get('Retry-After', '')
            try:
                delay = max(0, float(retry_after))
            except ValueError:
                try:
                    delay = max(0, (parsedate_to_datetime(retry_after) - datetime.now(timezone.utc)).total_seconds())
                except (TypeError, OverflowError, ValueError):
                    delay = min(60, 2 ** (attempt + 2))
            delay = min(120, max(delay, 2 ** (attempt + 2)))
            print(f'  Google API returned {response.status_code}; retrying in {delay:.0f}s...', flush=True)
            time.sleep(delay)
        for item in response.json().get('items', []):
            volume_id = item.get('id')
            if not volume_id or volume_id in seen:
                continue
            seen.add(volume_id)
            v = item.get('volumeInfo', {})
            results.append({
                'volume_id': volume_id,
                'title': v.get('title'),
                'subtitle': v.get('subtitle'),
                'authors': v.get('authors', []),
                'publisher': v.get('publisher'),
                'publishedDate': v.get('publishedDate'),
                'description': (v.get('description') or '')[:900],
                'pageCount': v.get('pageCount'),
                'categories': v.get('categories', []),
                'industryIdentifiers': v.get('industryIdentifiers', []),
                'language': v.get('language'),
                'infoLink': v.get('infoLink'),
            })
            if len(results) >= 10:
                return results
        if results:
            return results
        time.sleep(0.3)
    return results


def decide(book, candidates):
    if not candidates:
        return MatchDecision(decision='no_match', reason='Google Books returned no candidates.')
    prompt = {
        'local_book': {'title': book['title'], 'author': book['author']},
        'google_books_candidates': candidates,
    }
    response = chat(
        model=MODEL,
        messages=[
            {'role': 'system', 'content': (
                'You are a careful bibliographic entity-resolution expert. '
                'Determine whether a Google Books candidate represents the SAME literary work '
                'as the local book. Different editions and punctuation variants may be the same work. '
                'A shared title alone is not enough: check author and other evidence. '
                'Never assume an author mismatch is harmless. '
                'Select exactly one candidate volume_id only when evidence supports same_work. '
                'If none match, return no_match; if evidence is insufficient or contradictory, return uncertain. '
                'For no_match and uncertain set selected_volume_id to null. '
                'Do not invent bibliographic facts or volume IDs.'
            )},
            {'role': 'user', 'content': json.dumps(prompt, ensure_ascii=False)},
        ],
        format=MatchDecision.model_json_schema(),
        options={'temperature': 0, 'num_ctx': 8192},
    )
    decision = MatchDecision.model_validate_json(response.message.content)
    valid_ids = {c['volume_id'] for c in candidates}
    if decision.decision == 'same_work' and decision.selected_volume_id not in valid_ids:
        return MatchDecision(decision='uncertain', reason='Model selected a missing or invalid volume ID.')
    if decision.decision != 'same_work':
        decision.selected_volume_id = None
    return decision


def normalize(value):
    """Conservative normalization: Unicode, punctuation, whitespace, case."""
    value = unicodedata.normalize('NFKC', str(value or '')).casefold()
    value = value.replace('’', "'").replace('‘', "'")
    return ' '.join(re.findall(r'[^\W_]+', value, flags=re.UNICODE))


def normalize_author(value):
    """Accept 'Last, First' and 'First Last', but do not guess pseudonyms."""
    value = str(value or '').strip()
    if ',' in value:
        parts = [p.strip() for p in value.split(',')]
        if len(parts) == 2 and all(parts):
            value = parts[1] + ' ' + parts[0]
    return normalize(value)


def fast_match(book, candidates):
    """Only auto-accept exact normalized title AND author identity.

    If there are several matching editions, prefer the record with richer metadata.
    Missing/ambiguous authors go to Qwen instead.
    """
    title = normalize(book['title'])
    author = normalize_author(book['author'])
    if not title or not author:
        return None
    matches = [c for c in candidates
               if normalize(c.get('title')) == title
               and any(normalize_author(a) == author for a in (c.get('authors') or []))]
    if not matches:
        return None
    def richness(c):
        return (bool(c.get('description')), bool(c.get('industryIdentifiers')),
                bool(c.get('publisher')), bool(c.get('pageCount')),
                bool(c.get('publishedDate')))
    return max(matches, key=richness)


def atomic_json(path, data):
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def save_csv(path, rows, fieldnames):
    with path.open('w', newline='', encoding='utf-8-sig') as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--db', default='data/books.db')
    parser.add_argument('--out', default='data/enrichment_pilot')
    parser.add_argument('--limit', type=int, default=50)
    parser.add_argument('--seed', type=int, default=42)
    parser.add_argument('--request-delay', type=float, default=0.2, help='Seconds between successful Google Books lookups (default: 0.2)')
    parser.add_argument('--api-key', default=os.environ.get('GOOGLE_BOOKS_API_KEY'), help='Google Books API key (or set GOOGLE_BOOKS_API_KEY)')
    args = parser.parse_args()
    if not args.api_key:
        raise SystemExit('Google Books API key missing. Set GOOGLE_BOOKS_API_KEY in this Terminal, then retry.')
    print('Google Books API key detected (value hidden).', flush=True)

    db_path = Path(args.db)
    if not db_path.is_file():
        raise SystemExit(f'Database not found: {db_path}. Run from the project root or pass --db.')
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(f'file:{db_path.resolve()}?mode=ro', uri=True)
    try:
        columns = {r[1] for r in conn.execute('PRAGMA table_info(books)')}
        if not {'id', 'title', 'author'}.issubset(columns):
            raise SystemExit('Expected books table with id, title, author columns. Inspect your schema.')
        books = [dict(zip(('id', 'title', 'author'), row)) for row in conn.execute(
            'SELECT id, title, author FROM books WHERE title IS NOT NULL AND TRIM(title) != "" ORDER BY id'
        )]
    finally:
        conn.close()
    sample = books if args.limit >= len(books) else random.Random(args.seed).sample(books, min(args.limit, len(books)))
    save_csv(out / 'sample_50.csv', sample, ['id', 'title', 'author'])  # Legacy filename for importer compatibility

    cache_file = out / 'google_candidates.json'
    cache = json.loads(cache_file.read_text(encoding='utf-8')) if cache_file.exists() else {}
    result_file = out / 'matching_results.csv'
    fieldnames = ['book_id', 'local_title', 'local_author', 'decision', 'selected_volume_id',
                  'matched_title', 'matched_authors', 'reason', 'candidate_count', 'error', 'model', 'timestamp_utc']
    existing = {}
    if result_file.exists():
        with result_file.open(newline='', encoding='utf-8-sig') as f:
            existing = {r['book_id']: r for r in csv.DictReader(f)}
    session = requests.Session()
    for index, book in enumerate(sample, start=1):
        key = str(book['id'])
        if key in existing and not existing[key].get('error'):
            print(f'[{index}/{len(sample)}] Cached result: {book["title"]}', flush=True)
            continue
        print(f'[{index}/{len(sample)}] {book["title"]} — {book["author"]}', flush=True)
        try:
            if key not in cache:
                cache[key] = fetch_candidates(session, book['title'], book['author'], args.api_key)
                atomic_json(cache_file, cache)
                time.sleep(max(0, args.request_delay))
            candidates = cache[key]
            quick = fast_match(book, candidates)
            if quick:
                match = MatchDecision(decision='same_work', selected_volume_id=quick['volume_id'],
                                      reason='Exact normalized title and author; deterministic match.')
                method = 'python_exact_title_author'
            else:
                match = decide(book, candidates)
                method = MODEL
            chosen = next((c for c in candidates if c['volume_id'] == match.selected_volume_id), None)
            existing[key] = {
                'book_id': book['id'], 'local_title': book['title'], 'local_author': book['author'],
                'decision': match.decision, 'selected_volume_id': match.selected_volume_id or '',
                'matched_title': (chosen or {}).get('title') or '',
                'matched_authors': '; '.join((chosen or {}).get('authors', [])),
                'reason': match.reason, 'candidate_count': len(candidates), 'error': '',
                'model': method, 'timestamp_utc': datetime.now(timezone.utc).isoformat(),
            }
        except Exception as exc:
            existing[key] = {
                'book_id': book['id'], 'local_title': book['title'], 'local_author': book['author'],
                'decision': 'error', 'selected_volume_id': '', 'matched_title': '',
                'matched_authors': '', 'reason': '', 'candidate_count': len(cache.get(key, [])),
                'error': f'{type(exc).__name__}: {exc}', 'model': MODEL,
                'timestamp_utc': datetime.now(timezone.utc).isoformat(),
            }
            print('  ERROR:', existing[key]['error'], flush=True)
        save_csv(result_file, list(existing.values()), fieldnames)

    review_file = out / 'manual_review.csv'
    review_fields = fieldnames + ['human_decision', 'correct_volume_id', 'review_notes']
    previous_review = {}
    if review_file.exists():
        with review_file.open(newline='', encoding='utf-8-sig') as f:
            previous_review = {r['book_id']: r for r in csv.DictReader(f)}
    review = []
    for r in existing.values():
        old = previous_review.get(r['book_id'], {})
        review.append({**r, 'human_decision': old.get('human_decision', ''),
                       'correct_volume_id': old.get('correct_volume_id', ''),
                       'review_notes': old.get('review_notes', '')})
    save_csv(review_file, review, review_fields)
    from collections import Counter
    counts = Counter((r.get('model'), r.get('decision')) for r in existing.values())
    print('\nResults by method and decision:')
    for (method, decision), count in sorted(counts.items()):
        print(f'  {method}: {decision} = {count}')
    print(f'\nFinished. Review: {result_file} and {review_file}')
    print('Existing database was opened read-only; no book records were changed.')

if __name__ == '__main__':
    main()
