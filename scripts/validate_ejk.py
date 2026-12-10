
"""Validate Ezra Jack Keats award records without assuming every year has two winners."""
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / 'data/ejk_books.json'
OUTPUT = ROOT / 'data/ejk_validation.json'

# These are the award years actually listed in the supplied PDF.
SOURCE_YEARS = set(range(1999, 2027)) | {1986, 1987, 1989, 1991, 1993, 1995, 1997}
# Before 2001, the source lists only a Writer Winner.
ILLUSTRATOR_WINNER_YEARS = set(range(2001, 2027))

def normalize(s):
    return re.sub(r'\s+', ' ', s.casefold()).strip()

def main():
    records = json.loads(INPUT.read_text(encoding='utf-8'))
    issues, by_year, seen = [], defaultdict(list), set()
    for index, r in enumerate(records, 1):
        year, title = r.get('award_year'), r.get('title') or ''
        role, distinction = r.get('award_category'), r.get('distinction')
        recipient = r.get('award_recipient') or ''
        def flag(reason):
            issues.append({'record': index, 'year': year, 'title': title, 'reason': reason})
        if type(year) is not int or year not in SOURCE_YEARS:
            flag('Year not present in source list')
        if not title.strip(): flag('Missing title')
        if not recipient.strip(): flag('Missing award recipient')
        if role not in ('writer', 'illustrator'): flag('Invalid award category')
        if distinction not in ('winner', 'honor'): flag('Invalid distinction')
        if len(title) > 180: flag('Unusually long title')
        key = (year, normalize(title), normalize(recipient), role, distinction)
        if key in seen: flag('Duplicate award recipient/category entry')
        seen.add(key)
        if type(year) is int: by_year[year].append(r)
    for year in sorted(SOURCE_YEARS):
        rows = by_year.get(year, [])
        if not rows:
            issues.append({'year': year, 'reason': 'Missing award year'})
            continue
        for role in ('writer', 'illustrator'):
            expected = 1 if role == 'writer' or year in ILLUSTRATOR_WINNER_YEARS else 0
            actual = sum(r.get('award_category') == role and r.get('distinction') == 'winner' for r in rows)
            if actual != expected:
                issues.append({'year': year, 'reason': f'{role} winners: expected {expected}, found {actual}'})
    print('EJK VALIDATION')
    print('=' * 45)
    print('Records:', len(records))
    print('Years represented:', len(by_year))
    print('Validation flags:', len(issues))
    print('Missing source years:', sorted(SOURCE_YEARS - set(by_year)))
    print('Years not listed in source (not errors):', sorted(set(range(1986, 2027)) - SOURCE_YEARS))
    print('\nRecords by year:')
    for year in sorted(by_year, reverse=True):
        c = Counter((r['award_category'], r['distinction']) for r in by_year[year])
        print(f'{year}: {len(by_year[year])} records; writer winner={c[("writer", "winner")]}, '
              f'illustrator winner={c[("illustrator", "winner")]}, '
              f'honors={c[("writer", "honor")]+c[("illustrator", "honor")]}')
    print('\nIssues:')
    for issue in issues[:40]: print(issue)
    OUTPUT.write_text(json.dumps(issues, indent=2, ensure_ascii=False), encoding='utf-8')
    print('Saved:', OUTPUT)

if __name__ == '__main__':
    main()
