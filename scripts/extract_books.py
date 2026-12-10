"""Rule-based book-list extraction for Playing Preschool Year 1 and Year 2.

Usage:
    python scripts/extract_books.py --input data/books.pdf
    python scripts/extract_books.py --input data/books2.pdf
    python scripts/extract_books.py --input data/books2.pdf --page 27
    python scripts/extract_books.py --input data/books2.pdf --detect-only
"""
import argparse
import json
import re
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]

# The curriculum's topic names are kept in a local file that is not committed.
# Expected format:
#   {"year1": ["Topic", ...], "year2": ["Topic", ...],
#    "aliases": {"heading variant": "Topic", ...}}
TOPICS_FILE = ROOT / "data" / "curriculum_topics.json"


def load_topics(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return data["year1"], data["year2"], data.get("aliases", {})

BULLET = re.compile(r"^\s*[•▪◦]\s*")
AUTHOR = re.compile(r"^\s*(?:[•▪◦]\s*)?(?:by|written by|retold by|from)\s+(.+)$", re.I)
INLINE_AUTHOR = re.compile(r"^(.+?)\s+(?:by|written by|retold by|from)\s+(.+)$", re.I)


def clean(s):
    return " ".join(s.split()).strip()


def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", s.casefold()).strip()


def positioned_lines(page):
    result = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            value = clean("".join(span["text"] for span in line["spans"]))
            if value:
                x0, y0, x1, y1 = line["bbox"]
                result.append((value, x0, y0, x1, y1))
    return result


def detect_book_page(page, lines):
    """Find paired Books/Supplies headings without knowing the page number."""
    w, h = page.rect.width, page.rect.height
    books = [r for r in lines if norm(r[0]) == "books"
             and r[1] > w * .40 and h * .15 < r[2] < h * .80]
    supplies = [r for r in lines if norm(r[0]) == "supplies" and r[1] < w * .55]
    for b in sorted(books, key=lambda r: r[2]):
        if any(abs(s[2] - b[2]) < h * .15 for s in supplies):
            return b
    return None


def find_topic(lines, topics, height, aliases):
    """Match headings in the top fifth of the page, with a few layout aliases."""
    allowed = {norm(t): t for t in topics}
    for alias, canonical in aliases.items():
        if canonical in topics:
            allowed[alias] = canonical
    top = sorted((r for r in lines if r[2] < height * .20), key=lambda r: (r[2], r[1]))
    for value, *_ in top:
        key = norm(value)
        if key in allowed:
            return allowed[key]
        # Some headings contain separated words or punctuation.
        for candidate, canonical in allowed.items():
            if key.startswith(candidate + " unit"):
                return canonical
    # Some headings split the words into separate positioned text lines.
    combined = norm(" ".join(r[0] for r in top[:5]))
    for candidate, canonical in sorted(allowed.items(), key=lambda kv: -len(kv[0])):
        if combined.startswith(candidate + " ") or combined == candidate:
            return canonical
    return None


def book_lines(page, heading, lines):
    """Use text coordinates, not full-page reading order, to isolate book column."""
    w, h = page.rect.width, page.rect.height
    # Find the left edge of the book list from its bullet positions.
    # The column moves between units, so a fixed 47% crop loses books.
    candidate_bullets = [r[1] for r in lines if BULLET.match(r[0])
                         and r[2] > heading[4] + 8 and r[2] < h * .90
                         and r[1] > w * .40]
    if not candidate_bullets:
        return []
    left = min(candidate_bullets) - 8
    bottom = h * .94
    selected = [r for r in lines if r[2] >= heading[4] + 1
                and r[2] < bottom and r[1] >= left and r[1] < w * .98]
    return [r[0] for r in sorted(selected, key=lambda r: (round(r[2] / 3), r[1]))]


def parse_books(lines, topic, page_number, pdf_name):
    books, review = [], []
    pending = []
    started = False

    def finish(author=None):
        nonlocal pending
        title = clean(" ".join(pending))
        pending = []
        if not title:
            return
        if author:
            books.append({
                "title": title, "author": clean(author), "topic": topic,
                "source_pdf": pdf_name, "source_page": page_number,
                "age_min": None, "age_max": None,
            })
        else:
            review.append({"source_page": page_number, "topic": topic,
                           "title_candidate": title, "reason": "Missing author credit"})

    for line in lines:
        if topic == "Nursery Rhymes" and norm(line).startswith("list of nursery rhymes in the unit"):
            if pending:
                finish()
            break
        if not started:
            # Ignore introductory prose above the first bullet.
            if not BULLET.match(line):
                continue
            started = True
        author = AUTHOR.match(line)
        if author and pending:
            finish(author.group(1))
            continue
        if BULLET.match(line):
            content = clean(BULLET.sub("", line))
            if pending:
                finish()
            inline = INLINE_AUTHOR.match(content)
            if inline:
                pending = [inline.group(1)]
                finish(inline.group(2))
            else:
                pending = [content]
            continue
        if pending:
            inline = INLINE_AUTHOR.match(line)
            if inline:
                pending.append(inline.group(1))
                finish(inline.group(2))
            else:
                pending.append(line)
    if pending:
        finish()
    return books, review


def main():
    parser = argparse.ArgumentParser(description="Rule-based extraction from preschool PDFs")
    parser.add_argument("--input", type=Path, default=ROOT / "data" / "books.pdf")
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--page", type=int, default=None, help="Test one PDF page (1-based); do not save")
    parser.add_argument("--detect-only", action="store_true", help="Show detected book pages without saving")
    parser.add_argument("--topics-file", type=Path, default=TOPICS_FILE,
                        help="Local JSON file with the curriculum topic names (not committed)")
    args = parser.parse_args()
    pdf = args.input.resolve()
    if not pdf.is_file():
        parser.error(f"PDF not found: {pdf}")
    if not args.topics_file.is_file():
        parser.error(f"Topics file not found: {args.topics_file} (see TOPICS_FILE for the format)")
    year1_topics, year2_topics, aliases = load_topics(args.topics_file)
    year = 2 if args.input.stem.lower() == "books2" else 1
    topics = year2_topics if year == 2 else year1_topics
    suffix = "2" if year == 2 else ""
    output = args.output.resolve() if args.output else ROOT / "data" / f"extracted_books{suffix}.json"
    review_path = output.with_name(f"extraction_review{suffix}.json")

    records, review, detected = [], [], []
    with pymupdf.open(pdf) as doc:
        if args.page and not (1 <= args.page <= len(doc)):
            parser.error(f"--page must be between 1 and {len(doc)}")
        pages = [args.page] if args.page else range(1, len(doc) + 1)
        print(f"PDF: {pdf.name} | pages: {len(doc)} | curriculum: Year {year}")
        for page_number in pages:
            page = doc[page_number - 1]
            lines = positioned_lines(page)
            heading = detect_book_page(page, lines)
            if not heading:
                if args.page:
                    print(f"Page {page_number}: book-list headings not detected")
                continue
            detected.append(page_number)
            if args.detect_only:
                print(f"Detected book-list page: {page_number}")
                continue
            topic = find_topic(lines, topics, page.rect.height, aliases)
            if not topic:
                review.append({"source_page": page_number, "reason": "Topic not recognized"})
                print(f"Page {page_number}: topic not recognized")
                continue
            b, r = parse_books(book_lines(page, heading, lines), topic, page_number, pdf.name)
            records.extend(b)
            review.extend(r)
            if year == 2 and len(b) != 6:
                review.append({"source_page": page_number, "topic": topic,
                               "reason": f"Year 2 unit has {len(b)} books; check against PDF (typically 6)"})
            if not b:
                review.append({"source_page": page_number, "topic": topic,
                               "reason": "No complete books extracted"})
            print(f"Page {page_number} | {topic} | books: {len(b)} | review: {len(r)}")
    print(f"\nDetected pages: {len(detected)} | extracted: {len(records)} | review: {len(review)}")
    if args.detect_only:
        print("Pages:", detected)
        return
    if args.page:
        print(json.dumps({"books": records, "review": review}, ensure_ascii=False, indent=2))
        return
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    review_path.write_text(json.dumps({"detected_pages": detected, "review_items": review},
                                      ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved books: {output}")
    print(f"Saved review: {review_path}")
    print("IMPORTANT: Review and validate extracted records before importing into SQLite.")


if __name__ == "__main__":
    main()
