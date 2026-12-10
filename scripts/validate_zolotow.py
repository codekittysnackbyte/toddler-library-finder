"""Validate CCBC Charlotte Zolotow extraction; no database writes.
Run: python scripts/validate_zolotow.py
"""
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / 'data' / 'zolotow_books.json'
OUTPUT = ROOT / 'data' / 'zolotow_validation.json'
EXPECTED_PERIODS = {str(y) for y in range(1998, 2027) if y not in (2021, 2022)} | {'2021-2022'}
VALID_DISTINCTIONS = {'winner', 'honor', 'highly_commended'}


def norm(text):
    return re.sub(r'\W+', '', (text or '').casefold())


def main():
    records = json.loads(INPUT.read_text(encoding='utf-8'))
    issues = []
    by_period = defaultdict(list)
    seen_ids = {}
    for index, r in enumerate(records, 1):
        period = r.get('award_period')
        title = r.get('title') or ''
        book_id = str(r.get('ccbc_book_id') or '')
        def flag(reason):
            issues.append({'record': index, 'award_period': period,
                           'title': title, 'ccbc_book_id': book_id, 'reason': reason})
        if period not in EXPECTED_PERIODS:
            flag('Unexpected award period')
        if not title.strip(): flag('Missing title')
        if not (r.get('author') or '').strip(): flag('Missing author')
        if r.get('distinction') not in VALID_DISTINCTIONS: flag('Invalid distinction')
        if not book_id.isdigit(): flag('Invalid CCBC book ID')
        if len(title) > 200: flag('Suspiciously long title')
        expected_year = int(period) if isinstance(period, str) and period.isdigit() else None
        if r.get('award_year') != expected_year: flag('Award year disagrees with period')
        if book_id in seen_ids:
            flag(f'Duplicate CCBC book ID (first record {seen_ids[book_id]})')
        else:
            seen_ids[book_id] = index
        py = r.get('publication_year')
        if py is not None and (not isinstance(py, int) or not 1900 <= py <= 2026):
            flag('Suspicious publication year')
        pages = r.get('page_count')
        if pages is not None and (not isinstance(pages, int) or not 1 <= pages <= 500):
            flag('Suspicious page count')
        amin, amax = r.get('age_min'), r.get('age_max')
        if amin is not None and amax is not None and amin > amax:
            flag('Age range reversed')
        if period in EXPECTED_PERIODS:
            by_period[period].append(r)
    for period in sorted(EXPECTED_PERIODS, reverse=True):
        group = by_period.get(period, [])
        if not group:
            issues.append({'award_period': period, 'reason': 'Missing award period'})
            continue
        winners = sum(r.get('distinction') == 'winner' for r in group)
        if winners != 1:
            issues.append({'award_period': period,
                           'reason': f'Expected one winner, found {winners}'})
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(issues, indent=2, ensure_ascii=False), encoding='utf-8')
    print('CHARLOTTE ZOLOTOW VALIDATION')
    print('=' * 48)
    print('Records:', len(records))
    print('Award periods represented:', len(by_period))
    print('Validation flags:', len(issues))
    print('Missing periods:', sorted(EXPECTED_PERIODS - set(by_period)))
    print('\nRecords by award period:')
    for period in sorted(by_period, reverse=True):
        c = Counter(r.get('distinction') for r in by_period[period])
        print(f'{period}: {c["winner"]} winner(s), {c["honor"]} honor(s), '
              f'{c["highly_commended"]} highly commended')
    print('\nIssues:')
    if not issues: print('No structural validation flags found.')
    for issue in issues[:50]: print(issue)
    print('Saved:', OUTPUT)


if __name__ == '__main__':
    main()
