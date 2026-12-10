"""Extract Sibert Medal/Honor entries from the supplied ALA PDF.

Only writes data/sibert_books.json and data/sibert_review.json.
Does not change SQLite or ChromaDB.
"""
import json
import re
from collections import Counter
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
PDF_PATH = ROOT / 'data/award_pdfs/4sibert-medal-honor-books-to-present.pdf'
BOOKS_PATH = ROOT / 'data/sibert_books.json'
REVIEW_PATH = ROOT / 'data/sibert_review.json'

YEAR_RE = re.compile(r'^20(?:0[1-9]|1\d|2[0-6])$')
WINNER_RE = re.compile(r'^Medal\s+winner\s*:?$', re.I)
HONOR_RE = re.compile(r'^Honor\s+books?\s*:?$', re.I)
ROLE_START = re.compile(r',?\s+(?:written\s+and\s+illustrated\s+by|written\s+by|illustrated\s+by|by)\s+', re.I)
PUBLISHER_START = re.compile(r'\s+\((?=[^)]|$)')
FOOTER_RE = re.compile(r'^(?:©\s*)?(?:Association for Library Service to Children|American Library Association|www\.ala\.org)', re.I)


def clean(value):
    return re.sub(r'\s+', ' ', value).strip()


def paragraphs(page):
    """Use PDF blank lines as book boundaries, not publisher parentheses.

    This avoids merging malformed 2017 entries with their neighbors.
    """
    blocks, lines = [], []
    for raw in page.get_text('text', sort=True).splitlines() + ['']:
        line = clean(raw)
        if not line:
            if lines:
                blocks.append(clean(' '.join(lines)))
                lines = []
        elif FOOTER_RE.match(line):
            if lines:
                blocks.append(clean(' '.join(lines)))
                lines = []
        else:
            lines.append(line)
    return blocks


def split_title_credits(content):
    match = ROLE_START.search(content)
    if not match:
        return None, None
    return clean(content[:match.start()].rstrip(', ')), clean(content[match.start():].lstrip(', '))


def extract_roles(credits):
    """Keep verbatim credit strings and avoid guessing roles for simple 'by'."""
    result = {
        'author': None,
        'illustrator': None,
        'photographer': None,
        'translator': None,
        'artwork_by': None,
        'unspecified_creator': None,
    }
    # Split only on role transitions, not ordinary 'and' joining names.
    role_re = re.compile(
        r'(?<!\w)(written\s+and\s+illustrated\s+by|'
        r'written\s+by|illustrated\s+by|photographs\s+by|'
        r'translated\s+into\s+Cherokee\s+by|translated\s+by|'
        r'artwork\s+by|as\s+told\s+to|by)\s+', re.I
    )
    hits = list(role_re.finditer(credits))
    for i, match in enumerate(hits):
        role = clean(match.group(1)).lower()
        name = clean(credits[match.end():hits[i+1].start() if i+1 < len(hits) else len(credits)])
        name = name.strip(' ,.;')
        if not name:
            continue
        if role == 'written and illustrated by':
            result['author'] = name
            result['illustrator'] = name
        elif role == 'written by':
            result['author'] = name
        elif role == 'illustrated by':
            result['illustrator'] = name
        elif role == 'photographs by':
            result['photographer'] = name
        elif role.startswith('translated'):
            result['translator'] = name
        elif role == 'artwork by':
            result['artwork_by'] = name
        elif role == 'by':
            result['unspecified_creator'] = name
        # 'as told to' is preserved in raw_credits; not assumed to be author.
    return result


def parse_entry(raw, year, distinction, page_number):
    text = clean(raw)
    # The source has malformed/missing closing parentheses in some entries.
    # Take the FIRST parenthesis that follows a creator credit; do not require
    # a matching closing parenthesis. Preserve the original raw text.
    title, _ = split_title_credits(text)
    if title is None:
        return None, 'Cannot separate title and credits'
    marker = ROLE_START.search(text)
    tail = text[marker.start():]
    pub_match = PUBLISHER_START.search(tail)
    if pub_match:
        cut = marker.start() + pub_match.start()
        content = clean(text[:cut])
        publisher = clean(text[cut:]).lstrip(' (').rstrip(' )') or None
        publisher_balanced = text[cut:].count('(') == text[cut:].count(')')
    else:
        content = text
        publisher = None
        publisher_balanced = False
    title, credits = split_title_credits(content)
    if not title or not credits:
        return None, 'Cannot separate title and credits'
    roles = extract_roles(credits)
    record = {
        'title': title,
        'award_name': 'Robert F. Sibert Informational Book Medal',
        'award_year': year,
        'distinction': distinction,
        **roles,
        'publisher': publisher,
        'publisher_parentheses_balanced': publisher_balanced,
        'raw_credits': credits,
        'source_pdf': PDF_PATH.name,
        'source_page': page_number,
        'raw_text': text,
    }
    return record, None


def main():
    if not PDF_PATH.is_file():
        raise FileNotFoundError(f'PDF not found: {PDF_PATH}')
    records, reviews = [], []
    year, distinction = None, None

    def flag(reason, raw, page):
        reviews.append({'award_year': year, 'distinction': distinction,
                        'source_page': page, 'reason': reason, 'raw_text': raw})

    with pymupdf.open(PDF_PATH) as pdf:
        print(f'PDF: {PDF_PATH.name}\nPages: {len(pdf)}')
        for page_number, page in enumerate(pdf, 1):
            for block in paragraphs(page):
                if block.startswith('(Robert F.) Sibert') or block.startswith('The most distinguished'):
                    continue
                if YEAR_RE.fullmatch(block):
                    year = int(block)
                    distinction = None
                    continue
                if WINNER_RE.fullmatch(block):
                    distinction = 'winner'
                    continue
                if HONOR_RE.fullmatch(block):
                    distinction = 'honor'
                    continue
                if year is None or distinction is None:
                    flag('Text outside an award section', block, page_number)
                    continue
                record, error = parse_entry(block, year, distinction, page_number)
                if error:
                    flag(error, block, page_number)
                    continue
                records.append(record)
                if not record['publisher']:
                    flag('Publisher missing; needs review', block, page_number)
                elif not record['publisher_parentheses_balanced']:
                    flag('Publisher parentheses malformed; needs review', block, page_number)
                if record['unspecified_creator']:
                    flag('Creator role needs enrichment', block, page_number)
                if 'as told to' in record['raw_credits'].lower():
                    flag('Additional contributor role needs review', block, page_number)

    BOOKS_PATH.parent.mkdir(parents=True, exist_ok=True)
    BOOKS_PATH.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')
    REVIEW_PATH.write_text(json.dumps(reviews, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'\nExtracted records: {len(records)}')
    print(f'Review flags: {len(reviews)}')
    for reason, count in Counter(x['reason'] for x in reviews).most_common():
        print(f'  {count}: {reason}')
    print(f'\nSaved: {BOOKS_PATH}\nSaved: {REVIEW_PATH}')


if __name__ == '__main__':
    main()
