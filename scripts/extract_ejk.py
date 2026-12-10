
"""Extract Ezra Jack Keats award rows from the six-page, three-column PDF.
Run from project root: python scripts/extract_ejk.py
"""
import json
import re
from collections import Counter
from pathlib import Path
import pymupdf

ROOT = Path(__file__).resolve().parents[1]
PDF_PATH = ROOT / 'data/award_pdfs/5EJK-Award-Winners-Honors-List.pdf'
OUTPUT_PATH = ROOT / 'data/ejk_books.json'
REVIEW_PATH = ROOT / 'data/ejk_review.json'
YEAR_RE = re.compile(r'^(?:19|20)\d{2}$')
ROLE_RE = re.compile(r'^(?:(\d{4})\s+)?(Writer|Illustrator)\s+(Winner|Honor)$', re.I)

def tidy(text):
    return re.sub(r'\s+', ' ', text).strip()

def get_lines(page):
    """Use PDF coordinates so titles and recipient columns do not run together."""
    lines = []
    for block in page.get_text('dict')['blocks']:
        for line in block.get('lines', []):
            spans = line['spans']
            text = tidy(''.join(s['text'] for s in spans))
            if not text:
                continue
            x0, y0, x1, y1 = line['bbox']
            lines.append({'text': text, 'x': x0, 'y': (y0 + y1)/2})
    return sorted(lines, key=lambda x: (round(x['y'], 1), x['x']))

def main():
    if not PDF_PATH.exists():
        raise FileNotFoundError(f'Expected PDF at {PDF_PATH}')
    records, reviews = [], []
    with pymupdf.open(PDF_PATH) as pdf:
        for page_number, page in enumerate(pdf, 1):
            lines = get_lines(page)
            year = None
            title_parts = []
            recipient = None
            role = None
            # Row is complete when the award-category column appears.
            # A multiline title is carried forward until that row.
            for item in lines:
                t, x = item['text'], item['x']
                if x < 150 and YEAR_RE.fullmatch(t) and 1986 <= int(t) <= 2026:
                    year = int(t)
                    title_parts = []
                    recipient = role = None
                    continue
                if year is None or item['y'] > 740:
                    continue
                if x < 245:
                    title_parts.append(t)
                elif 245 <= x < 395:
                    recipient = t if recipient is None else recipient + ' ' + t
                elif 395 <= x < 570:
                    m = ROLE_RE.fullmatch(t)
                    if not m:
                        reviews.append({'source_page': page_number, 'award_year': year,
                                        'reason': 'Unrecognized award label', 'raw_text': t})
                        continue
                    if m.group(1) and int(m.group(1)) != year:
                        reviews.append({'source_page': page_number, 'award_year': year,
                                        'reason': 'Year in award label disagrees', 'raw_text': t})
                    role, distinction = m.group(2).lower(), m.group(3).lower()
                    title = tidy(' '.join(title_parts))
                    if not title or not recipient:
                        reviews.append({'source_page': page_number, 'award_year': year,
                                        'reason': 'Incomplete award row', 'raw_text': t,
                                        'title_parts': title_parts, 'recipient': recipient})
                    else:
                        records.append({
                            'title': title,
                            'award_name': 'Ezra Jack Keats Book Award',
                            'award_year': year,
                            'distinction': 'winner' if distinction == 'winner' else 'honor',
                            'award_category': role,
                            'award_recipient': recipient,
                            'author': recipient if role == 'writer' else None,
                            'illustrator': recipient if role == 'illustrator' else None,
                            'publisher': None,
                            'source_pdf': PDF_PATH.name,
                            'source_page': page_number,
                            'raw_text': f'{title} | {recipient} | {t}',
                        })
                    title_parts = []
                    recipient = role = None
            if title_parts or recipient:
                reviews.append({'source_page': page_number, 'award_year': year,
                                'reason': 'Unfinished row at end of page',
                                'title_parts': title_parts, 'recipient': recipient})
    OUTPUT_PATH.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding='utf-8')
    REVIEW_PATH.write_text(json.dumps(reviews, indent=2, ensure_ascii=False), encoding='utf-8')
    print('EJK EXTRACTION')
    print('Records:', len(records))
    print('Years:', len({r['award_year'] for r in records}))
    print('Review flags:', len(reviews))
    for reason, count in Counter(r['reason'] for r in reviews).items():
        print(f'  {reason}: {count}')
    print('Saved:', OUTPUT_PATH)
    print('Saved:', REVIEW_PATH)

if __name__ == '__main__':
    main()
