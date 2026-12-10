"""Validate structural integrity of the Geisel extraction without changing data."""
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / 'data/geisel_books.json'
OUTPUT = ROOT / 'data/geisel_validation.json'
START_YEAR, END_YEAR = 2006, 2026


def normalize(value):
    return re.sub(r'\s+', ' ', str(value or '').casefold()).strip()


def main():
    records = json.loads(INPUT.read_text(encoding='utf-8'))
    by_year = defaultdict(list)
    flags = []
    seen = set()

    def flag(reason, year=None, title=None, record=None):
        flags.append({'record': record, 'award_year': year, 'title': title, 'reason': reason})

    for index, item in enumerate(records, 1):
        year = item.get('award_year')
        title = str(item.get('title') or '').strip()
        distinction = item.get('distinction')
        if type(year) is not int or not START_YEAR <= year <= END_YEAR:
            flag('Invalid award year', year, title, index)
        else:
            by_year[year].append(item)
        if not title:
            flag('Missing title', year, title, index)
        if distinction not in ('winner', 'honor'):
            flag('Invalid distinction', year, title, index)
        if len(title) > 180:
            flag('Suspiciously long title; inspect for merged entries', year, title, index)
        if re.search(r'\b(?:written|illustrated|photographs)\s+by\b', title, re.I):
            flag('Credit appears in title', year, title, index)
        if not item.get('publisher'):
            flag('Missing publisher', year, title, index)
        if not any(item.get(k) for k in ('author', 'illustrator', 'photographer', 'unspecified_creator')):
            flag('Missing creator information', year, title, index)
        key = (year, distinction, normalize(title))
        if key in seen:
            flag('Possible duplicate', year, title, index)
        seen.add(key)

    missing_years = sorted(set(range(START_YEAR, END_YEAR + 1)) - set(by_year))
    for year in missing_years:
        flag('Missing award year', year)
    for year, items in sorted(by_year.items()):
        winners = sum(item.get('distinction') == 'winner' for item in items)
        if winners != 1:
            flag(f'Expected 1 medal winner, found {winners}', year)
        honors = sum(item.get('distinction') == 'honor' for item in items)
        if honors == 0:
            flag('No honor books extracted; verify source', year)

    print('GEISEL VALIDATION')
    print('=' * 45)
    print(f'Total extracted records: {len(records)}')
    print(f'Award years represented: {len(by_year)}')
    print(f'Validation flags: {len(flags)}')
    print('\nRecords by year:')
    for year in sorted(by_year, reverse=True):
        counts = Counter(r.get('distinction') for r in by_year[year])
        print(f"{year}: {counts['winner']} winner(s), {counts['honor']} honor(s)")
    print(f'\nMissing years: {missing_years if missing_years else "None"}')
    print('\nValidation flags:')
    if not flags:
        print('No validation flags found.')
    for item in flags:
        print(f"{item['award_year']} | {item['title']} | {item['reason']}")
    OUTPUT.write_text(json.dumps(flags, indent=2, ensure_ascii=False), encoding='utf-8')
    print(f'\nSaved: {OUTPUT}')


if __name__ == '__main__':
    main()
