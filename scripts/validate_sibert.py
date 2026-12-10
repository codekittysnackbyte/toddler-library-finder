"""Structural validation of data/sibert_books.json; does not modify records."""
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INPUT_PATH = ROOT / 'data/sibert_books.json'
OUTPUT_PATH = ROOT / 'data/sibert_validation.json'
START_YEAR, END_YEAR = 2001, 2026


def normalize(value):
    return re.sub(r'\s+', ' ', str(value or '').casefold()).strip()


def main():
    books = json.loads(INPUT_PATH.read_text(encoding='utf-8'))
    issues = []
    years = defaultdict(list)
    seen = set()

    def flag(reason, book=None, year=None):
        issues.append({
            'award_year': year if year is not None else (book or {}).get('award_year'),
            'title': (book or {}).get('title'),
            'reason': reason,
            'source_page': (book or {}).get('source_page'),
        })

    for book in books:
        year = book.get('award_year')
        title = str(book.get('title') or '').strip()
        distinction = book.get('distinction')
        if type(year) is not int or not START_YEAR <= year <= END_YEAR:
            flag('Invalid year', book)
            continue
        years[year].append(book)
        if not title:
            flag('Missing title', book)
        if distinction not in ('winner', 'honor'):
            flag('Invalid distinction', book)
        if not book.get('raw_credits'):
            flag('Missing creator credits', book)
        if len(title) > 200:
            flag('Unusually long title; check entry boundaries', book)
        if re.search(r'\b(?:written|illustrated|photographs)\s+by\b', title, re.I):
            flag('Creator credits appear inside title', book)
        key = (year, distinction, normalize(title))
        if key in seen:
            flag('Possible duplicate', book)
        seen.add(key)

    missing_years = sorted(set(range(START_YEAR, END_YEAR + 1)) - set(years))
    for year in missing_years:
        flag('Missing award year', year=year)
    for year, items in sorted(years.items()):
        winners = sum(x.get('distinction') == 'winner' for x in items)
        if winners != 1:
            flag(f'Expected 1 medal winner, found {winners}', year=year)

    OUTPUT_PATH.write_text(json.dumps({
        'record_count': len(books),
        'years_represented': len(years),
        'missing_years': missing_years,
        'issues': issues,
    }, ensure_ascii=False, indent=2), encoding='utf-8')

    print('SIBERT VALIDATION')
    print('=' * 45)
    print(f'Total extracted records: {len(books)}')
    print(f'Award years represented: {len(years)}')
    print(f'Missing years: {missing_years if missing_years else "None"}')
    print(f'Validation flags: {len(issues)}')
    print('\nRecords by year:')
    for year in sorted(years, reverse=True):
        counts = Counter(x.get('distinction') for x in years[year])
        print(f'{year}: {counts["winner"]} winner(s), {counts["honor"]} honor(s)')
    print('\nValidation flags:')
    for item in issues[:40]:
        print(f'{item["award_year"]} | {item["title"]} | {item["reason"]}')
    if not issues:
        print('No structural validation flags found.')
    print(f'\nSaved: {OUTPUT_PATH}')


if __name__ == '__main__':
    main()
