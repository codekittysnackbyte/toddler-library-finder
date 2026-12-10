#!/usr/bin/env python3
"""Read-only Google Books metadata pilot for Toddler Library Finder.

Run from the project root:
  python scripts/enrich_books.py --limit 30
  python scripts/enrich_books.py --limit 30 --api-key YOUR_KEY
  python scripts/enrich_books.py --limit 30 --offline-fixture path/to/responses.json

Writes CSV/JSON only. Never updates SQLite or ChromaDB.
"""
import argparse
import csv
import datetime as dt
import difflib
import html
import json
import os
import random
import re
import sqlite3
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DEFAULT_DB = BASE / 'data' / 'books.db'
DEFAULT_OUT = BASE / 'data' / 'google_books_pilot'
API_URL = 'https://www.googleapis.com/books/v1/volumes'


def normalize(value):
    value = unicodedata.normalize('NFKD', str(value or '')).casefold()
    value = ''.join(ch for ch in value if not unicodedata.combining(ch))
    value = value.replace('&', ' and ')
    return ' '.join(re.findall(r'[a-z0-9]+', value))


def clean_description(value):
    if not value:
        return ''
    value = re.sub(r'<\s*br\s*/?\s*>', '\n', value, flags=re.I)
    value = re.sub(r'</\s*(p|div)\s*>', '\n', value, flags=re.I)
    value = re.sub(r'<[^>]+>', ' ', value)
    return re.sub(r'[ \t]+', ' ', html.unescape(value)).strip()


def name_variants(name):
    name = str(name or '').strip()
    out = {normalize(name)}
    if ',' in name:
        parts = [p.strip() for p in name.split(',', 1)]
        out.add(normalize(parts[1] + ' ' + parts[0]))
    return {x for x in out if x}


def author_similarity(expected, candidates):
    if not normalize(expected) or normalize(expected) in {'unknown', 'unknown author', 'not available'}:
        return None
    variants = name_variants(expected)
    if not candidates:
        return None
    scores = []
    for candidate in candidates:
        for x in variants:
            for y in name_variants(candidate):
                xt, yt = set(x.split()), set(y.split())
                score = difflib.SequenceMatcher(None, x, y).ratio()
                if xt and yt and xt == yt:
                    score = 1.0
                scores.append(score)
    return max(scores) if scores else None


def evaluate(book, volume):
    info = volume.get('volumeInfo') or {}
    title = info.get('title') or ''
    a = normalize(book['title'])
    b = normalize(title)
    title_score = difflib.SequenceMatcher(None, a, b).ratio() if a and b else 0
    if a == b and a:
        title_score = 1.0
    # Google sometimes puts a subtitle into the title; modest allowance only.
    if a and b and (b.startswith(a + ' ') or a.startswith(b + ' ')):
        title_score = max(title_score, 0.91)
    authors = info.get('authors') or []
    author_score = author_similarity(book['author'], authors)
    if author_score is None:
        score = title_score
    else:
        score = 0.72 * title_score + 0.28 * author_score
    if title_score >= 0.96 and (author_score is None or author_score >= 0.88):
        label = 'strong_candidate' if author_score is not None else 'review_missing_author'
    elif title_score >= 0.84 and (author_score is None or author_score >= 0.66):
        label = 'review'
    else:
        label = 'weak_candidate'
    # Never auto-approve: editions/adaptations may differ.
    return {'score': round(score, 4), 'title_similarity': round(title_score, 4),
            'author_similarity': round(author_score, 4) if author_score is not None else None,
            'classification': label}


def get_books(db):
    uri = 'file:' + urllib.parse.quote(str(db.resolve()), safe='/') + '?mode=ro'
    with sqlite3.connect(uri, uri=True) as con:
        con.execute('PRAGMA query_only=ON')
        rows = con.execute('''SELECT b.id, b.title, b.author, b.isbn,
                     CASE WHEN EXISTS (SELECT 1 FROM book_sources s WHERE s.book_id=b.id)
                          THEN 1 ELSE 0 END AS curriculum
                     FROM books b ORDER BY b.id''').fetchall()
    return [dict(zip(['id','title','author','isbn','curriculum'], row)) for row in rows]


def select_books(books, limit, seed, curriculum_count):
    rng = random.Random(seed)
    curriculum = [b for b in books if b['curriculum']]
    award_only = [b for b in books if not b['curriculum']]
    n_curriculum = min(curriculum_count, limit, len(curriculum))
    chosen = rng.sample(curriculum, n_curriculum)
    remaining = limit - len(chosen)
    chosen += rng.sample(award_only, min(remaining, len(award_only)))
    remaining = limit - len(chosen)
    if remaining:
        chosen_ids = {b['id'] for b in chosen}
        leftovers = [b for b in books if b['id'] not in chosen_ids]
        chosen += rng.sample(leftovers, min(remaining, len(leftovers)))
    return chosen


def request_google(book, api_key, timeout, retries, delay):
    # Plain text rather than intitle:/inauthor: to tolerate search API regressions.
    query = ' '.join([book['title'], book['author'] or '']).strip()
    params = {'q': query, 'maxResults': '10', 'printType': 'books', 'projection': 'full'}
    if api_key:
        params['key'] = api_key
    url = API_URL + '?' + urllib.parse.urlencode(params)
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'ToddlerLibraryFinder-Pilot/1.0', 'Accept': 'application/json'})
            with urllib.request.urlopen(req, timeout=timeout) as response:
                data = json.load(response)
            if not isinstance(data, dict):
                raise ValueError('Unexpected Google Books response')
            return data
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == retries:
                raise RuntimeError(f'Google Books HTTP {exc.code}: {exc.reason}') from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            if attempt == retries:
                raise RuntimeError(f'Google Books request failed: {exc}') from exc
        time.sleep(delay * (2 ** attempt))
    raise RuntimeError('Request failed')


def make_candidate(book, volume, rank):
    info = volume.get('volumeInfo') or {}
    score = evaluate(book, volume)
    ids = info.get('industryIdentifiers') or []
    identifiers = [{'type': str(x.get('type') or ''), 'identifier': str(x.get('identifier') or '')}
                   for x in ids if isinstance(x, dict)]
    links = info.get('imageLinks') or {}
    return {
        'book_id': book['id'], 'catalog_title': book['title'], 'catalog_author': book['author'],
        'curriculum': bool(book['curriculum']), 'search_rank': rank,
        'google_volume_id': volume.get('id'), 'google_title': info.get('title'),
        'google_subtitle': info.get('subtitle'), 'google_authors': info.get('authors') or [],
        'description': clean_description(info.get('description')),
        'publisher': info.get('publisher'), 'published_date': info.get('publishedDate'),
        'page_count': info.get('pageCount'), 'categories': info.get('categories') or [],
        'language': info.get('language'), 'identifiers': identifiers,
        'thumbnail': links.get('thumbnail'), 'preview_link': info.get('previewLink'),
        'average_rating': info.get('averageRating'), 'ratings_count': info.get('ratingsCount'),
        **score
    }


def write_csv(path, rows, fields):
    with path.open('w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        for row in rows:
            writer.writerow({key: json.dumps(row[key], ensure_ascii=False) if isinstance(row.get(key), (dict,list)) else row.get(key)
                             for key in fields})


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--db', type=Path, default=DEFAULT_DB)
    parser.add_argument('--output', type=Path, default=DEFAULT_OUT)
    parser.add_argument('--limit', type=int, default=30)
    parser.add_argument('--curriculum-count', type=int, default=10)
    parser.add_argument('--seed', type=int, default=42)
    parser.add_argument('--api-key', default=os.environ.get('GOOGLE_BOOKS_API_KEY', ''))
    parser.add_argument('--delay', type=float, default=0.5)
    parser.add_argument('--timeout', type=float, default=15.0)
    parser.add_argument('--retries', type=int, default=2)
    parser.add_argument('--offline-fixture', type=Path, help='Optional JSON mapping book ID strings to API response objects for offline tests')
    args = parser.parse_args()
    if args.limit < 1 or args.curriculum_count < 0 or args.delay < 0 or args.timeout <= 0 or args.retries < 0:
        parser.error('Invalid numeric argument')
    if not args.db.is_file():
        parser.error(f'Database not found: {args.db}')
    books = get_books(args.db)
    selected = select_books(books, args.limit, args.seed, args.curriculum_count)
    fixtures = json.loads(args.offline_fixture.read_text(encoding='utf-8')) if args.offline_fixture else None
    args.output.mkdir(parents=True, exist_ok=True)
    results = []
    candidates = []
    errors = 0
    for i, book in enumerate(selected, 1):
        print(f'[{i}/{len(selected)}] #{book["id"]} {book["title"][:65]}', flush=True)
        try:
            response = fixtures.get(str(book['id']), {'items': []}) if fixtures is not None else request_google(
                book, args.api_key, args.timeout, args.retries, args.delay)
            volumes = response.get('items') or []
            book_candidates = [make_candidate(book, v, rank) for rank, v in enumerate(volumes, 1) if isinstance(v, dict)]
            book_candidates.sort(key=lambda x: (x['score'], bool(x['description'])), reverse=True)
            candidates.extend(book_candidates)
            best = book_candidates[0] if book_candidates else None
            results.append({'book_id': book['id'], 'title': book['title'], 'author': book['author'],
                            'curriculum': bool(book['curriculum']), 'status': 'candidates_found' if best else 'no_results',
                            'candidate_count': len(book_candidates), 'best_volume_id': best['google_volume_id'] if best else None,
                            'best_title': best['google_title'] if best else None,
                            'best_authors': best['google_authors'] if best else [],
                            'best_score': best['score'] if best else None,
                            'best_classification': best['classification'] if best else 'no_results',
                            'best_has_description': bool(best['description']) if best else False,
                            'review_decision': '', 'review_notes': ''})
        except (RuntimeError, ValueError, TypeError, KeyError) as exc:
            errors += 1
            results.append({'book_id': book['id'], 'title': book['title'], 'author': book['author'],
                            'curriculum': bool(book['curriculum']), 'status': 'api_error',
                            'candidate_count': 0, 'best_volume_id': None, 'best_title': None,
                            'best_authors': [], 'best_score': None, 'best_classification': 'api_error',
                            'best_has_description': False, 'review_decision': '', 'review_notes': str(exc)})
            print(f'  ERROR: {exc}', file=sys.stderr)
        if fixtures is None and i < len(selected):
            time.sleep(args.delay)
    summary = {
        'generated_utc': dt.datetime.now(dt.timezone.utc).isoformat(), 'mode': 'read_only_pilot',
        'database': str(args.db.resolve()), 'database_book_count': len(books),
        'selected_books': len(selected), 'selected_curriculum_books': sum(b['curriculum'] for b in selected),
        'selected_award_only_books': sum(not b['curriculum'] for b in selected),
        'books_with_candidates': sum(r['status'] == 'candidates_found' for r in results),
        'books_with_no_results': sum(r['status'] == 'no_results' for r in results),
        'api_errors': errors, 'total_candidates': len(candidates),
        'strong_best_candidates': sum(r['best_classification'] == 'strong_candidate' for r in results),
        'best_candidates_with_descriptions': sum(r['best_has_description'] for r in results),
        'warning': 'Scores are heuristics, not verified matches. Do not import without manual review.'
    }
    (args.output / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    (args.output / 'candidates.json').write_text(json.dumps(candidates, ensure_ascii=False, indent=2), encoding='utf-8')
    write_csv(args.output / 'review_books.csv', results,
              ['book_id','title','author','curriculum','status','candidate_count','best_volume_id','best_title',
               'best_authors','best_score','best_classification','best_has_description','review_decision','review_notes'])
    write_csv(args.output / 'all_candidates.csv', candidates,
              ['book_id','catalog_title','catalog_author','curriculum','search_rank','google_volume_id','google_title',
               'google_authors','score','title_similarity','author_similarity','classification','description',
               'identifiers','publisher','published_date','page_count','categories','language','average_rating','ratings_count','preview_link'])
    print('\nGOOGLE BOOKS PILOT (READ ONLY)')
    for k, v in summary.items():
        if k not in ('generated_utc','database','warning'):
            print(f'{k}: {v}')
    print(f'Outputs: {args.output.resolve()}')
    print('SQLite and ChromaDB unchanged. All matches require review.')
    if errors:
        print('Some API requests failed; see review_books.csv for details.')
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
