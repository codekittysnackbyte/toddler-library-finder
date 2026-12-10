
import json
import re
from pathlib import Path

import pymupdf


ROOT = Path(__file__).resolve().parents[1]

PDF_PATH = (
    ROOT
    / "data"
    / "award_pdfs"
    / "1batchelder-award-honor-books-to-present.pdf"
)

OUTPUT_PATH = ROOT / "data" / "batchelder_books.json"
REVIEW_PATH = ROOT / "data" / "batchelder_review.json"

YEAR_PATTERN = re.compile(r"^(?:19|20)\d{2}$")

HONOR_PATTERN = re.compile(
    r"^honors?\s*:$",
    re.IGNORECASE,
)

TITLE_PATTERN = re.compile(
    r",\s+for\s+(.+?)"
    r"(?="
    r",\s*(?:written(?:\s+and\s+illustrated)?|"
    r"illustrated|illus\.?|retold|adapted|translated)\s+by\b"
    r"|\s+by\s+"
    r"|$"
    r")",
    re.IGNORECASE,
)

FOOTER_PATTERNS = (
    "Association for Library Service to Children",
    "American Library Association",
    "www.ala.org/alsc",
)


def clean(text):
    return " ".join(text.split()).strip()


def extract_paragraphs(page):
    """
    Extract paragraphs while preserving standalone
    year and Honor/Honors headings.
    """
    text = page.get_text("text", sort=True)

    lines = text.splitlines()
    paragraphs = []
    buffer = []

    def flush():
        if buffer:
            paragraphs.append(clean(" ".join(buffer)))
            buffer.clear()

    for line in lines:
        line = line.strip()

        if not line:
            flush()
            continue

        # Remove repeating page headers and footers.
        if any(
            footer.lower() in line.lower()
            for footer in FOOTER_PATTERNS
        ):
            flush()
            continue

        # Year headings must remain separate.
        if YEAR_PATTERN.fullmatch(line):
            flush()
            paragraphs.append(line)
            continue

        # Honor headings must remain separate.
        if HONOR_PATTERN.fullmatch(line):
            flush()
            paragraphs.append(line)
            continue

        # A new publisher/book entry begins.
        if re.search(r",\s+for\s+", line, re.IGNORECASE):
            flush()
            buffer.append(line)
            continue

        # Continuation of an existing entry.
        if buffer:
            buffer.append(line)

    flush()
    return paragraphs


def parse_entry(text, year, distinction, page_number):
    match = TITLE_PATTERN.search(text)

    if not match:
        return None

    title = clean(match.group(1))
    publisher = clean(text[:match.start()])

    if not title or not publisher:
        return None

    return {
        "title": title,
        "publisher": publisher,
        "award_name": "Mildred L. Batchelder Award",
        "award_year": year,
        "distinction": distinction,
        "source_pdf": PDF_PATH.name,
        "source_page": page_number,
        "raw_text": text,
    }


def main():
    if not PDF_PATH.exists():
        raise FileNotFoundError(
            f"Cannot find PDF: {PDF_PATH}"
        )

    records = []
    review = []

    current_year = None
    distinction = "winner"

    with pymupdf.open(PDF_PATH) as pdf:
        print(f"PDF: {PDF_PATH.name}")
        print(f"Pages: {len(pdf)}")

        for page_number, page in enumerate(pdf, start=1):
            paragraphs = extract_paragraphs(page)

            for paragraph in paragraphs:

                if YEAR_PATTERN.fullmatch(paragraph):
                    current_year = int(paragraph)
                    distinction = "winner"
                    continue

                if HONOR_PATTERN.fullmatch(paragraph):
                    distinction = "honor"
                    continue

                if current_year is None:
                    continue

                if not re.search(
                    r",\s+for\s+",
                    paragraph,
                    re.IGNORECASE,
                ):
                    continue

                record = parse_entry(
                    paragraph,
                    current_year,
                    distinction,
                    page_number,
                )

                if record:
                    records.append(record)
                else:
                    review.append({
                        "award_year": current_year,
                        "source_page": page_number,
                        "raw_text": paragraph,
                        "reason": "Could not parse title",
                    })

    OUTPUT_PATH.write_text(
        json.dumps(
            records,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    REVIEW_PATH.write_text(
        json.dumps(
            review,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    print(f"\nExtracted records: {len(records)}")
    print(f"Records needing review: {len(review)}")

    print("\n2020 extracted records:")
    for record in records:
        if record["award_year"] == 2020:
            print(
                record["award_year"],
                record["distinction"],
                record["title"],
            )

    print("\nFirst 5 extracted records:")
    for record in records[:5]:
        print(
            record["award_year"],
            record["distinction"],
            record["title"],
        )

    print(f"\nSaved: {OUTPUT_PATH}")
    print(f"Saved: {REVIEW_PATH}")


if __name__ == "__main__":
    main()
