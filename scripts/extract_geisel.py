"""Extract Geisel Medal winners and honors from the ALSC PDF.
Run from anywhere: python scripts/extract_geisel.py
Only writes data/geisel_books.json and data/geisel_review.json.
"""
import json
import re
from collections import Counter
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
PDF_PATH = ROOT / 'data/award_pdfs/3geisel-medal-honor-books-to-present.pdf'
OUTPUT_PATH = ROOT / 'data/geisel_books.json'
REVIEW_PATH = ROOT / 'data/geisel_review.json'

YEAR_RE = re.compile(r'^20(?:0[6-9]|1\d|2\d)$')
MEDAL_RE = re.compile(r'^Medal Winner\s*:??\s*$', re.I)
HONOR_RE = re.compile(r'^Honor Books?\s*:??\s*$', re.I)
PUBLISHER_END_RE = re.compile(r'\([^()]+\)\s*(?:20\d{2})?\s*$')
PUBLISHER_RE = re.compile(r'\(([^()]*)\)\s*(?:20\d{2})?\s*$')
CREDIT_START_RE = re.compile(
    r',?\s+(?=(?:written\s+(?:and|&)\s+illustrated\s+by|'
    r'illustrated\s+(?:and|&)\s+written\s+by|'
    r'written\s+by|illustrated\s+by|by)\s+)', re.I
)
FOOTER_PARTS = (
    'Association for Library Service to Children',
    'American Library Association',
    'www.ala.org/alsc',
)


def clean(text):
    return re.sub(r'\s+', ' ', text).strip()


def lines_from_page(page):
    for raw in page.get_text('text', sort=True).splitlines():
        line = clean(raw)
        if not line or any(part in line for part in FOOTER_PARTS):
            continue
        if line.startswith('(Theodor Seuss) Geisel Award winners'):
            continue
        yield line


def extract_roles(credits):
    """Retain names as printed; don't infer roles from a bare 'by'."""
    author = illustrator = photographer = unspecified_creator = None
    combined = re.match(
        r'(?:written\s+(?:and|&)\s+illustrated|'
        r'illustrated\s+(?:and|&)\s+written)\s+by\s+(.+)$',
        credits, re.I
    )
    if combined:
        author = illustrator = clean(combined.group(1)).rstrip(' .')
    else:
        writer = re.search(r'\bwritten\s+by\s+(.+?)(?=\s+(?:and\s+)?illustrated\s+by\b|,\s*illustrated\s+by\b|$)', credits, re.I)
        if writer:
            author = clean(writer.group(1)).rstrip(' ,.')
        artist = re.search(r'\b(?:created\s+and\s+)?illustrated\s+by\s+(.+?)(?=,\s*written\s+by\b|$)', credits, re.I)
        if artist:
            illustrator = clean(artist.group(1)).rstrip(' .')
        photos = re.search(r'\bphotographs\s+by\s+(.+)$', credits, re.I)
        if photos:
            photographer = clean(photos.group(1)).rstrip(' .')
        # 'by Eric Litwin, created and illustrated by James Dean'
        simple = re.match(r'by\s+(.+?)(?=,\s*(?:created\s+and\s+illustrated|illustrated|photographs)\s+by\b|$)', credits, re.I)
        if simple:
            unspecified_creator = clean(simple.group(1)).rstrip(' ,.')
    return author, illustrator, photographer, unspecified_creator


def parse_entry(text, year, distinction, page_number):
    original = clean(text)
    pub_match = PUBLISHER_RE.search(original)
    if not pub_match:
        return None, 'Missing publisher / incomplete entry'
    publisher = clean(pub_match.group(1))
    content = clean(original[:pub_match.start()])
    # Commas and exclamation points in titles are allowed.
    split = CREDIT_START_RE.search(content)
    if not split:
        return None, 'Cannot separate title and credits'
    title = clean(content[:split.start()]).rstrip(' ,')
    credits = clean(content[split.end():]).lstrip(' ,')
    if not title or not credits:
        return None, 'Empty title or credits'
    author, illustrator, photographer, unspecified_creator = extract_roles(credits)
    return {
        'title': title,
        'award_name': 'Theodor Seuss Geisel Award',
        'award_year': year,
        'distinction': distinction,
        'author': author,
        'illustrator': illustrator,
        'photographer': photographer,
        'unspecified_creator': unspecified_creator,
        'publisher': publisher,
        'raw_credits': credits,
        'source_pdf': PDF_PATH.name,
        'source_page': page_number,
        'raw_text': original,
    }, None


def main():
    if not PDF_PATH.exists():
        raise FileNotFoundError(f'PDF not found: {PDF_PATH}')
    records, review = [], []
    year = distinction = None
    buffer, buffer_page = [], None

    def flag(reason, text, page):
        review.append({
            'award_year': year, 'distinction': distinction,
            'source_page': page, 'reason': reason, 'raw_text': text,
        })

    def flush():
        nonlocal buffer, buffer_page
        if not buffer:
            return
        text = clean(' '.join(buffer))
        page = buffer_page
        buffer, buffer_page = [], None
        if year is None or distinction is None:
            flag('Entry without year or distinction', text, page)
            return
        record, error = parse_entry(text, year, distinction, page)
        if error:
            flag(error, text, page)
            return
        records.append(record)
        if record['unspecified_creator']:
            flag('Creator role needs enrichment', text, page)
        if not record['illustrator'] and not record['unspecified_creator'] and not record['photographer']:
            flag('Illustrator not explicitly identified', text, page)

    with pymupdf.open(PDF_PATH) as pdf:
        print(f'PDF: {PDF_PATH.name}\nPages: {len(pdf)}')
        for page_number, page in enumerate(pdf, 1):
            for line in lines_from_page(page):
                if YEAR_RE.fullmatch(line):
                    flush()
                    year = int(line)
                    distinction = None
                    continue
                if MEDAL_RE.fullmatch(line):
                    flush()
                    distinction = 'winner'
                    continue
                if HONOR_RE.fullmatch(line):
                    flush()
                    distinction = 'honor'
                    continue
                if year is None:
                    continue
                if buffer_page is None:
                    buffer_page = page_number
                buffer.append(line)
                if PUBLISHER_END_RE.search(clean(' '.join(buffer))):
                    flush()
        flush()

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding='utf-8')
    REVIEW_PATH.write_text(json.dumps(review, indent=2, ensure_ascii=False), encoding='utf-8')
    print(f'\nExtracted records: {len(records)}')
    print(f'Review flags: {len(review)}')
    for reason, count in Counter(r['reason'] for r in review).most_common():
        print(f'  {count}: {reason}')
    print('\nYear samples:')
    for sample_year in (2026, 2013, 2010, 2009, 2006):
        items = [r for r in records if r['award_year'] == sample_year]
        print(f'  {sample_year}: {len(items)} records')
        for item in items[:2]:
            print(f"    {item['distinction']}: {item['title']}")
    print(f'\nSaved: {OUTPUT_PATH}\nSaved: {REVIEW_PATH}')


if __name__ == '__main__':
    main()
