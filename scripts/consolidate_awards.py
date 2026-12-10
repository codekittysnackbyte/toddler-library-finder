
#!/usr/bin/env python3
"""Review-first consolidation of six award JSON datasets.

Run from project root:
    python scripts/consolidate_awards.py

Does not write to SQLite, ChromaDB, or any input JSON files.
Outputs go to data/award_consolidation/.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path

SOURCES = {
    'batchelder': 'batchelder_books.json',
    'caldecott': 'caldecott_books.json',
    'geisel': 'geisel_books.json',
    'sibert': 'sibert_books.json',
    'ejk': 'ejk_books.json',
    'zolotow': 'zolotow_books.json',
}
AWARD_NAMES = {
    'batchelder': 'Mildred L. Batchelder Award',
    'caldecott': 'Randolph Caldecott Medal',
    'geisel': 'Theodor Seuss Geisel Award',
    'sibert': 'Robert F. Sibert Informational Book Medal',
    'ejk': 'Ezra Jack Keats Book Award',
    'zolotow': 'Charlotte Zolotow Award',
}
PUNCT = re.compile(r'[^\w\s]', re.UNICODE)
SPACE = re.compile(r'\s+')


def clean(value):
    return SPACE.sub(' ', str(value or '')).strip()


def normalize(value):
    s = unicodedata.normalize('NFKD', clean(value)).casefold()
    s = ''.join(c for c in s if not unicodedata.combining(c))
    s = s.replace('&', ' and ')
    return SPACE.sub(' ', PUNCT.sub(' ', s)).strip()


def normalize_person(value):
    s = clean(value)
    if ',' in s and s.count(',') == 1:
        last, first = [x.strip() for x in s.split(',', 1)]
        if last and first:
            s = first + ' ' + last
    return normalize(s)


def contributors(row):
    result = set()
    for field in ('author', 'illustrator', 'translator', 'photographer',
                  'artwork_by', 'unspecified_creator'):
        value = row.get(field)
        if isinstance(value, str) and value.strip():
            # Do not split multi-person credit strings: ambiguous names stay intact.
            result.add(normalize_person(value))
    if row.get('award_recipient'):
        result.add(normalize_person(row['award_recipient']))
    return result - {''}


def author_names(row):
    value = row.get('author')
    return {normalize_person(value)} if isinstance(value, str) and value.strip() else set()


def publication_year(row):
    value = row.get('publication_year')
    try:
        return int(value) if value is not None and str(value).strip() else None
    except (ValueError, TypeError):
        return None


def source_rows(data_dir, allow_missing):
    rows, missing = [], []
    for source, filename in SOURCES.items():
        path = data_dir / filename
        if not path.is_file():
            missing.append(str(path))
            continue
        data = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(data, dict):
            # Supports common wrapper formats, but rejects unknown structures.
            data = next((data[k] for k in ('records', 'books', 'awards') if isinstance(data.get(k), list)), None)
        if not isinstance(data, list):
            raise ValueError(f'{path}: expected a JSON array of records')
        for position, row in enumerate(data, 1):
            if not isinstance(row, dict):
                raise ValueError(f'{path}: record {position} is not an object')
            if not clean(row.get('title')):
                raise ValueError(f'{path}: record {position} has no title')
            rows.append({
                'record_id': f'{source}:{position:04d}',
                'source_dataset': source,
                'source_file': filename,
                'source_position': position,
                'record': row,
            })
    if missing and not allow_missing:
        raise FileNotFoundError('Missing award JSON files:\n  ' + '\n  '.join(missing) +
                                '\nRun all six extractors first, or pass --allow-missing for a partial test.')
    if not rows:
        raise ValueError('No award records found')
    return rows, missing


class UnionFind:
    def __init__(self, count):
        self.parent = list(range(count))
    def root(self, i):
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i
    def join(self, a, b):
        ra, rb = self.root(a), self.root(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def pair_assessment(a, b):
    x, y = a['record'], b['record']
    ta, tb = normalize(x.get('title')), normalize(y.get('title'))
    if not ta or not tb:
        return None
    same_title = ta == tb
    similarity = SequenceMatcher(None, ta, tb).ratio()
    # No need to inspect weakly similar titles.
    if not same_title and similarity < 0.76:
        return None
    authors_a, authors_b = author_names(x), author_names(y)
    people_a, people_b = contributors(x), contributors(y)
    author_match = bool(authors_a & authors_b)
    person_match = bool(people_a & people_b)
    author_conflict = bool(authors_a and authors_b and not author_match)
    ya, yb = publication_year(x), publication_year(y)
    year_conflict = ya is not None and yb is not None and abs(ya - yb) > 2
    # Only automatically merge when title AND author match exactly after normalization.
    # If one source lacks author, matching another contributor is not enough.
    auto = same_title and author_match and not year_conflict
    if auto:
        return {'decision': 'auto_merge', 'reason': 'Exact normalized title and matching author',
                'similarity': round(similarity, 3)}
    if same_title:
        reason = ('Same title, different recorded authors' if author_conflict else
                  'Same title, publication years differ' if year_conflict else
                  'Same title, insufficient author evidence')
    elif person_match:
        reason = 'Similar titles and shared contributor; check subtitle/edition'
    elif similarity >= 0.90:
        reason = 'Very similar titles without a confirmed shared contributor'
    else:
        return None
    return {'decision': 'review', 'reason': reason, 'similarity': round(similarity, 3)}


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def write_csv(path, rows, fields):
    with path.open('w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def consolidate(data_dir, output_dir, allow_missing=False):
    rows, missing = source_rows(data_dir, allow_missing)
    uf = UnionFind(len(rows))
    title_groups = defaultdict(list)
    for i, item in enumerate(rows):
        title_groups[normalize(item['record']['title'])].append(i)

    # Exact-title pairs, plus fuzzy pairs only within shared first-token buckets.
    # The bucket reduces comparisons but may miss some typo/transposition candidates.
    candidates = set()
    for group in title_groups.values():
        for pos, i in enumerate(group):
            for j in group[pos + 1:]:
                candidates.add((i, j))
    buckets = defaultdict(list)
    for i, item in enumerate(rows):
        tokens = normalize(item['record']['title']).split()
        if tokens:
            buckets[tokens[0]].append(i)
    for group in buckets.values():
        for pos, i in enumerate(group):
            for j in group[pos + 1:]:
                if normalize(rows[i]['record']['title']) != normalize(rows[j]['record']['title']):
                    candidates.add((i, j))

    review_pairs = []
    auto_pairs = []
    for i, j in sorted(candidates):
        result = pair_assessment(rows[i], rows[j])
        if not result:
            continue
        entry = {
            'record_id_a': rows[i]['record_id'], 'record_id_b': rows[j]['record_id'],
            'source_a': rows[i]['source_dataset'], 'source_b': rows[j]['source_dataset'],
            'title_a': rows[i]['record']['title'], 'title_b': rows[j]['record']['title'],
            'author_a': rows[i]['record'].get('author'),
            'author_b': rows[j]['record'].get('author'),
            **result,
        }
        if result['decision'] == 'auto_merge':
            uf.join(i, j)
            auto_pairs.append(entry)
        else:
            review_pairs.append(entry)

    clusters = defaultdict(list)
    for i in range(len(rows)):
        clusters[uf.root(i)].append(i)
    ordered = sorted(clusters.values(), key=lambda g: min(g))
    books = []
    recognitions = []
    book_id_by_row = {}
    for number, group in enumerate(ordered, 1):
        book_id = f'AWB{number:05d}'  # provisional; not a permanent database ID
        for i in group:
            book_id_by_row[i] = book_id
        entries = [rows[i] for i in group]
        # Keep source metadata untouched; canonical title is provisional.
        chosen = max(entries, key=lambda e: (
            bool(e['record'].get('author')),
            bool(e['record'].get('publication_year')),
            len(clean(e['record'].get('title'))),
        ))['record']
        books.append({
            'provisional_book_id': book_id,
            'title': chosen['title'],
            'normalized_title': normalize(chosen['title']),
            'author': chosen.get('author'),
            'publication_year': publication_year(chosen),
            'source_record_ids': [e['record_id'] for e in entries],
            'source_awards': sorted({e['source_dataset'] for e in entries}),
            'source_record_count': len(entries),
            'needs_metadata_enrichment': not bool(chosen.get('author')),
        })
        for e in entries:
            r = e['record']
            recognitions.append({
                'provisional_book_id': book_id,
                'record_id': e['record_id'],
                'award_key': e['source_dataset'],
                'award_name': r.get('award_name') or AWARD_NAMES[e['source_dataset']],
                'award_year': r.get('award_year'),
                'award_period': r.get('award_period'),
                'distinction': r.get('distinction'),
                'award_category': r.get('award_category'),
                'award_recipient': r.get('award_recipient'),
                'source_pdf': r.get('source_pdf'),
                'source_page': r.get('source_page'),
                'source_record': r,  # all original fields preserved
            })

    for pair in review_pairs:
        i = next(i for i, r in enumerate(rows) if r['record_id'] == pair['record_id_a'])
        j = next(i for i, r in enumerate(rows) if r['record_id'] == pair['record_id_b'])
        pair['provisional_book_id_a'] = book_id_by_row[i]
        pair['provisional_book_id_b'] = book_id_by_row[j]
        pair['review_decision'] = ''
        pair['review_notes'] = ''
    cross_award = [b for b in books if len(b['source_awards']) > 1]
    report = {
        'input_records': len(rows),
        'source_counts': dict(Counter(r['source_dataset'] for r in rows)),
        'missing_files': missing,
        'provisional_unique_books': len(books),
        'automatic_pair_matches': len(auto_pairs),
        'automatic_records_collapsed': len(rows) - len(books),
        'cross_award_books': len(cross_award),
        'review_pairs': len(review_pairs),
        'notes': [
            'Provisional IDs are not stable identifiers; do not import them as permanent IDs.',
            'Fuzzy matches are never automatically merged.',
            'Automatic matches require identical normalized titles and authors.',
            'Missing authors or variant contributor formats can prevent valid merges.',
            'Fuzzy candidate discovery is limited to titles sharing their first normalized word.',
            'Award records are preserved individually even when their books are merged.',
            'No SQLite or ChromaDB writes occur.',
        ],
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    write_json(output_dir / 'canonical_books.json', books)
    write_json(output_dir / 'book_awards.json', recognitions)
    write_json(output_dir / 'auto_matches.json', auto_pairs)
    write_json(output_dir / 'match_review.json', review_pairs)
    write_json(output_dir / 'consolidation_report.json', report)
    write_csv(output_dir / 'match_review.csv', review_pairs,
              ['record_id_a', 'record_id_b', 'provisional_book_id_a', 'provisional_book_id_b',
               'source_a', 'source_b', 'title_a', 'title_b', 'author_a', 'author_b',
               'similarity', 'reason', 'review_decision', 'review_notes'])
    print('AWARD CONSOLIDATION (review-first)')
    for key in ('input_records', 'provisional_unique_books', 'automatic_records_collapsed',
                'cross_award_books', 'review_pairs'):
        print(f'{key}: {report[key]}')
    print('Outputs:', output_dir)
    if missing:
        print('WARNING: Partial run; missing:', ', '.join(missing))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, default=Path(__file__).resolve().parents[1] / 'data')
    parser.add_argument('--output-dir', type=Path, default=None)
    parser.add_argument('--allow-missing', action='store_true', help='Only for partial testing')
    args = parser.parse_args()
    consolidate(args.data_dir, args.output_dir or args.data_dir / 'award_consolidation', args.allow_missing)


if __name__ == '__main__':
    main()
