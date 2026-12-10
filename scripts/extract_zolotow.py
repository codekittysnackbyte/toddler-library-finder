"""Extract Charlotte Zolotow Award records from a CCBC booklist PDF.

Run: python scripts/extract_zolotow.py
Does not modify SQLite or ChromaDB.
"""
import json
import re
from collections import Counter
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
PDF_DIR = ROOT / 'data' / 'award_pdfs'
OUTPUT = ROOT / 'data' / 'zolotow_books.json'
REVIEW = ROOT / 'data' / 'zolotow_review.json'
PDF_GLOB = '6Charlotte Zolotow Award*.pdf'

YEAR_RE = re.compile(r'^(?:19|20)\d{2}(?:\s*[-–]\s*(?:19|20)\d{2})?$')
BOOK_ID_RE = re.compile(r'\(\s*\?\s*bookId\s*=\s*(\d+)\s*&\s*booklistId\s*=\s*3\s*\)', re.I)
PUB_YEAR_RE = re.compile(r',\s*((?:19|20)\d{2})\s*\.')
PAGES_RE = re.compile(r'\b(\d{1,3})\s+pages?\b', re.I)
AGE_RANGE_RE = re.compile(r'\b(?:Ages?\s*)?(\d{1,2})\s*[-–]\s*(\d{1,2})\b', re.I)
AGE_MONTHS_RE = re.compile(r'\b(?:Ages?\s*)?(\d{1,2})\s+months?\s*[-–]\s*(\d{1,2})\s+years?\b', re.I)
AGE_OLDER_RE = re.compile(r'\bAges?\s+(\d{1,2})\s+and\s+older\b', re.I)


def clean(text):
    return re.sub(r'\s+', ' ', text).strip()


def resolve_pdf():
    matches = sorted(PDF_DIR.glob(PDF_GLOB))
    if len(matches) != 1:
        raise FileNotFoundError(
            f'Expected exactly one PDF matching {PDF_GLOB!r} in {PDF_DIR}; found {len(matches)}'
        )
    return matches[0]


def split_chunks(page):
    # Blank vertical gaps in this browser-print PDF separate book cards.
    return [clean(c) for c in re.split(r'\n\s*\n\s*\n+', page.get_text('text', sort=True)) if clean(c)]


def parse_ages(metadata):
    # Only inspect text after the publication year, to avoid reading a title's numbers as ages.
    tail = PUB_YEAR_RE.split(metadata, maxsplit=1)
    tail = tail[2] if len(tail) > 2 else metadata
    months = AGE_MONTHS_RE.search(tail)
    if months:
        return None, int(months.group(2)), int(months.group(1)), 'months_to_years'
    older = AGE_OLDER_RE.search(tail)
    if older:
        return int(older.group(1)), None, None, 'and_older'
    # Prefer range at the end, after any page-count metadata.
    ranges = list(AGE_RANGE_RE.finditer(tail))
    if ranges:
        m = ranges[-1]
        low, high = int(m.group(1)), int(m.group(2))
        if 0 <= low <= high <= 18:
            return low, high, None, 'years'
    return None, None, None, None


def parse_card(chunk, award_period, distinction, page_number, source_name):
    id_match = BOOK_ID_RE.search(chunk)
    if not id_match:
        return None, 'Missing CCBC book ID'
    title = clean(chunk[:id_match.start()].rstrip(' ('))
    remainder = clean(chunk[id_match.end():])
    author_match = re.search(r'^by\s+(.+?)(?=\s+Illustrated\s+by\s+|$)', remainder, re.I)
    if not author_match:
        return None, 'Missing or unrecognized author credit'
    author_raw = clean(author_match.group(1)).rstrip(',')
    # Four CCBC cards omit 'Illustrated by' and put the publisher immediately
    # after the author. These exact source-backed corrections avoid guessing.
    NO_ILLUSTRATOR_CREDITS = {
        '6350': ('Sidman, Joyce', 'Houghton Mifflin Harcourt'),
        '7644': ('Galindo, Renata', 'Schwartz & Wade'),
        '6673': ('Katz, Jon', 'Henry Holt'),
        '6629': ('Grey, Mini', 'Alfred A. Knopf'),
    }
    author = author_raw  # Preserve CCBC's "Surname, Given" source form.
    rest = clean(remainder[author_match.end():])
    illustrator = None
    if rest.lower().startswith('illustrated by '):
        illustrator_and_pub = rest[len('illustrated by '):]
        # Illustrator ends at a sentence-ending period; initials such as "E. B." are possible,
        # so split at a period followed by a likely publisher rather than every period.
        match = re.search(r'\.\s+(?=[A-Z][A-Za-z/&+’\'\- ]{1,50},?\s|(?:19|20)\d{2})', illustrator_and_pub)
        if match:
            illustrator = clean(illustrator_and_pub[:match.start()])
            rest = clean(illustrator_and_pub[match.end():])
        else:
            rest = illustrator_and_pub
    if id_match.group(1) in NO_ILLUSTRATOR_CREDITS:
        known_author, known_publisher = NO_ILLUSTRATOR_CREDITS[id_match.group(1)]
        if author_raw.startswith(known_author) and known_publisher in author_raw:
            author = known_author
            rest = known_publisher + ' ' + author_raw.split(known_publisher, 1)[1] + ' ' + rest
    publication = PUB_YEAR_RE.search(rest)
    publication_year = int(publication.group(1)) if publication else None
    publisher = clean(rest[:publication.start()]) if publication else None
    if publisher:
        publisher = publisher.rstrip(' ,.;') or None
    pages_match = PAGES_RE.search(rest)
    pages = int(pages_match.group(1)) if pages_match else None
    age_min, age_max, age_min_months, age_format = parse_ages(rest)
    record = {
        'title': title,
        'award_name': 'Charlotte Zolotow Award',
        'award_period': award_period,
        # Combined 2021-2022 period is not assigned an invented single year.
        'award_year': int(award_period) if award_period.isdigit() else None,
        'distinction': distinction,
        'author': author,
        'illustrator': illustrator,
        'publisher': publisher,
        'publication_year': publication_year,
        'page_count': pages,
        'age_min': age_min,
        'age_max': age_max,
        'age_min_months': age_min_months,
        'age_format': age_format,
        'ccbc_book_id': id_match.group(1),
        'source_pdf': source_name,
        'source_page': page_number,
        'raw_text': chunk,
    }
    return record, None


def main():
    pdf_path = resolve_pdf()
    records, reviews = [], []
    period, distinction = None, None
    with pymupdf.open(pdf_path) as pdf:
        print(f'PDF: {pdf_path.name}\nPages: {len(pdf)}')
        for page_number, page in enumerate(pdf, 1):
            for chunk in split_chunks(page):
                if YEAR_RE.fullmatch(chunk):
                    period = re.sub(r'\s*[-–]\s*', '-', chunk)
                    distinction = None
                    continue
                label = chunk.casefold().rstrip(':')
                if label in ('winner', 'honor book', 'honor books', 'highly commended',
                             'highly commended titles'):
                    distinction = ('winner' if label == 'winner' else
                                   'honor' if label.startswith('honor') else 'highly_commended')
                    continue
                if 'bookId=' not in chunk and not re.search(r'bookId\s*=', chunk, re.I):
                    continue
                if period is None or distinction is None:
                    reviews.append({'source_page': page_number, 'award_period': period,
                                    'reason': 'Book card without award heading', 'raw_text': chunk})
                    continue
                record, error = parse_card(chunk, period, distinction, page_number, pdf_path.name)
                if error:
                    reviews.append({'source_page': page_number, 'award_period': period,
                                    'reason': error, 'raw_text': chunk})
                    continue
                records.append(record)
                for key in ('illustrator', 'publisher', 'publication_year', 'page_count', 'age_format'):
                    if record[key] is None:
                        reviews.append({'source_page': page_number, 'award_period': period,
                                        'ccbc_book_id': record['ccbc_book_id'],
                                        'title': record['title'], 'reason': f'{key} needs review'})
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding='utf-8')
    REVIEW.write_text(json.dumps(reviews, indent=2, ensure_ascii=False), encoding='utf-8')
    print(f'\nExtracted records: {len(records)}')
    print(f'Award periods represented: {len({r["award_period"] for r in records})}')
    print(f'Review flags: {len(reviews)}')
    for reason, count in Counter(r['reason'] for r in reviews).most_common():
        print(f'  {count}: {reason}')
    for period_check in ('2026', '2021-2022', '1998'):
        subset = [r for r in records if r['award_period'] == period_check]
        print(f'{period_check}: {len(subset)} records; '
              f'{Counter(r["distinction"] for r in subset)}')
    print('Saved:', OUTPUT)
    print('Saved:', REVIEW)


if __name__ == '__main__':
    main()
