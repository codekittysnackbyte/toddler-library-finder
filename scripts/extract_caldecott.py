
import json
import re
from collections import Counter
from pathlib import Path

import pymupdf


# ==========================================
# 1. FILE PATHS
# ==========================================

ROOT = Path(__file__).resolve().parents[1]

PDF_PATH = (
    ROOT
    / "data"
    / "award_pdfs"
    / "2caldecott-medal-honors-to-present.pdf"
)

OUTPUT_PATH = ROOT / "data" / "caldecott_books.json"
REVIEW_PATH = ROOT / "data" / "caldecott_review.json"


# ==========================================
# 2. REGULAR EXPRESSIONS
# ==========================================

# Handles:
# 2026 Medal Winner
# 1968 Honor Books::
# 2004 Medal Winner: The Man Who Walked...
#
# Group 1: year
# Group 2: heading type
# Group 3: optional book text on the same line

HEADING = re.compile(
    r"^((?:19|20)\d{2})\s+"
    r"(Medal Winner|Honor Books?|Honors?)"
    r"\s*:*\s*(.*)$",
    re.IGNORECASE,
)

HONOR_HEADING = re.compile(
    r"^Honor Books?\s*:*\s*$",
    re.IGNORECASE,
)

CREDIT_MARKER = re.compile(
    r",?\s+(?:"
    r"illustrated and written by|"
    r"written and illustrated by|"
    r"retold and illustrated by|"
    r"illustrated by|"
    r"illus\.\s*by|"
    r"written by|"
    r"retold by|"
    r"by"
    r")\s+",
    re.IGNORECASE,
)

HEADER_PREFIXES = (
    "Association for Library Service",
    "Caldecott Medal & Honor Books",
    "American Library Association",
    "www.ala.org",
)


# ==========================================
# 3. HELPER FUNCTIONS
# ==========================================

def clean(value):
    return re.sub(r"\s+", " ", value).strip()


def extract_lines(page):
    lines = page.get_text(
        "text",
        sort=True,
    ).splitlines()

    result = []

    for line in lines:
        line = clean(line)

        if not line:
            continue

        if any(
            line.startswith(prefix)
            for prefix in HEADER_PREFIXES
        ):
            continue

        result.append(line)

    return result


def split_title_credits(text):
    match = CREDIT_MARKER.search(text)

    if not match:
        return None, None

    title = clean(
        text[:match.start()].rstrip(",")
    )

    credits = clean(
        text[match.start():].lstrip(", ")
    )

    return title, credits


# ==========================================
# 4. EXTRACT CREATOR ROLES
# ==========================================

def extract_roles(credits):
    illustrator = None
    author = None
    unspecified_creator = None

    # Examples:
    # written and illustrated by Dan Santat
    # illustrated and written by Shawn Harris
    # retold and illustrated by Marcia Brown

    combined = re.search(
        r"(?:written and illustrated|"
        r"illustrated and written|"
        r"retold and illustrated)\s+by\s+(.+?)"
        r"(?=;|,\s*(?:written|illustrated)\s+by|$)",
        credits,
        re.IGNORECASE,
    )

    if combined:
        name = clean(combined.group(1))

        illustrator = name
        author = name

        return (
            illustrator,
            author,
            unspecified_creator,
        )

    # Examples:
    # illustrated by Jerry Pinkney
    # illus. by Rebecca Lee Kunz

    illus = re.search(
        r"(?:illustrated|illus\.)\s+by\s+(.+?)"
        r"(?=;|,\s*written\s+by|$)",
        credits,
        re.IGNORECASE,
    )

    if illus:
        illustrator = clean(
            illus.group(1)
        )

    # Examples:
    # written by Matthew Burgess
    # ; text: Karen Ackerman

    writer = re.search(
        r"(?:written\s+by|;\s*text:\s*)\s*(.+?)"
        r"(?=;|,\s*(?:illustrated|illus\.)\s+by|$)",
        credits,
        re.IGNORECASE,
    )

    if writer:
        author = clean(
            writer.group(1)
        )

    # Examples:
    # by Jashar Awan
    # by Ed Young
    #
    # Do not assume this person is specifically
    # the illustrator or author.

    if not illustrator and not author:
        simple = re.match(
            r"by\s+(.+)$",
            credits,
            re.IGNORECASE,
        )

        if simple:
            unspecified_creator = clean(
                simple.group(1)
            )

    return (
        illustrator,
        author,
        unspecified_creator,
    )


# ==========================================
# 5. PARSE BOOK ENTRY
# ==========================================

def parse_book(
    text,
    year,
    distinction,
    page_number,
):
    text = clean(text)

    # Known formatting exception:
    # 2000 Medal Winner.
    #
    # PDF extraction omitted "by" before
    # the creator's name.

    if (
        year == 2000
        and text == (
            "Joseph Had a Little Overcoat "
            "Simms Taback (Viking)"
        )
    ):
        text = (
            "Joseph Had a Little Overcoat "
            "by Simms Taback (Viking)"
        )

    # Publisher is normally the final
    # parenthesized portion of the entry.

    publisher_match = re.search(
        r"\(([^()]*)\)\s*$",
        text,
    )

    if publisher_match:
        publisher = clean(
            publisher_match.group(1)
        )

        content = clean(
            text[:publisher_match.start()]
        )

    else:
        # Preserve records without a publisher.
        publisher = None
        content = text

    title, credits = split_title_credits(
        content
    )

    if not title or not credits:
        return (
            None,
            "Cannot separate title and credits",
        )

    (
        illustrator,
        author,
        unspecified_creator,
    ) = extract_roles(credits)

    record = {
        "title": title,
        "award_name": "Caldecott Medal",
        "award_year": year,
        "distinction": distinction,
        "illustrator": illustrator,
        "author": author,
        "unspecified_creator": unspecified_creator,
        "publisher": publisher,
        "raw_credits": credits,
        "source_pdf": PDF_PATH.name,
        "source_page": page_number,
        "raw_text": text,
    }

    return record, None


# ==========================================
# 6. MAIN EXTRACTION
# ==========================================

def main():
    if not PDF_PATH.exists():
        raise FileNotFoundError(
            f"Cannot find PDF: {PDF_PATH}"
        )

    records = []
    review = []

    current_year = None
    distinction = None

    buffer = []
    buffer_page = None

    def flag(
        reason,
        text,
        page_number,
    ):
        review.append({
            "award_year": current_year,
            "distinction": distinction,
            "source_page": page_number,
            "reason": reason,
            "raw_text": text,
        })

    def flush():
        nonlocal buffer, buffer_page

        if not buffer:
            return

        text = clean(
            " ".join(buffer)
        )

        page_number = buffer_page

        buffer = []
        buffer_page = None

        if (
            current_year is None
            or distinction is None
        ):
            flag(
                "Entry without award heading",
                text,
                page_number,
            )
            return

        record, error = parse_book(
            text,
            current_year,
            distinction,
            page_number,
        )

        if error:
            flag(
                error,
                text,
                page_number,
            )
            return

        records.append(record)

        # Missing publisher is a metadata
        # enrichment issue, not an extraction
        # failure.

        if not record["publisher"]:
            flag(
                "Publisher missing; needs enrichment",
                text,
                page_number,
            )

        # Preserve creator names when the
        # PDF does not explicitly identify
        # their roles.

        if record["unspecified_creator"]:
            flag(
                "Creator role needs enrichment",
                text,
                page_number,
            )

        elif not record["illustrator"]:
            flag(
                "Illustrator not explicitly identified",
                text,
                page_number,
            )

    # ==========================================
    # 7. READ PDF
    # ==========================================

    with pymupdf.open(PDF_PATH) as pdf:
        print(
            f"PDF: {PDF_PATH.name}"
        )

        print(
            f"Pages: {len(pdf)}"
        )

        for page_number, page in enumerate(
            pdf,
            start=1,
        ):

            for line in extract_lines(page):

                # ----------------------------------
                # A. DETECT YEAR / AWARD HEADING
                # ----------------------------------

                heading = HEADING.match(line)

                if heading:
                    # Finish the previous book
                    # before changing year or
                    # distinction.

                    flush()

                    current_year = int(
                        heading.group(1)
                    )

                    heading_type = (
                        heading.group(2).lower()
                    )

                    distinction = (
                        "winner"
                        if "winner" in heading_type
                        else "honor"
                    )

                    # Handle entries where the
                    # book starts on the same
                    # line as the heading.
                    #
                    # Example:
                    # 2004 Medal Winner:
                    # The Man Who Walked...

                    remaining_text = clean(
                        heading.group(3)
                    )

                    if remaining_text:
                        buffer_page = page_number
                        buffer.append(
                            remaining_text
                        )

                        # If the same-line entry
                        # is already complete,
                        # flush it immediately.

                        if re.search(
                            r"\([^()]*\)\s*$",
                            remaining_text,
                        ):
                            flush()

                    continue

                # ----------------------------------
                # B. DETECT HONOR HEADING
                # ----------------------------------

                if HONOR_HEADING.match(line):
                    flush()

                    distinction = "honor"
                    continue

                # ----------------------------------
                # C. IGNORE TEXT BEFORE FIRST YEAR
                # ----------------------------------

                if current_year is None:
                    continue

                # ----------------------------------
                # D. ACCUMULATE BOOK TEXT
                # ----------------------------------

                if buffer_page is None:
                    buffer_page = page_number

                buffer.append(line)

                combined = clean(
                    " ".join(buffer)
                )

                # A publisher parenthesis at the
                # end normally indicates that
                # the book entry is complete.

                if re.search(
                    r"\([^()]*\)\s*$",
                    combined,
                ):
                    flush()

        # Preserve the final entry, including
        # entries without a publisher.

        flush()

    # ==========================================
    # 8. SAVE JSON OUTPUT
    # ==========================================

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

    # ==========================================
    # 9. PRINT SUMMARY
    # ==========================================

    counts = Counter(
        item["reason"]
        for item in review
    )

    print(
        f"\nExtracted records: {len(records)}"
    )

    print(
        f"Review flags: {len(review)}"
    )

    print("\nReview breakdown:")

    for reason, count in counts.most_common():
        print(
            f"  {count}: {reason}"
        )

    # ==========================================
    # 10. CHECK IMPORTANT YEARS
    # ==========================================

    print("\nImportant year checks:")

    for year in (
        2026,
        2004,
        2000,
        1968,
        1950,
        1938,
    ):
        matches = [
            book
            for book in records
            if book["award_year"] == year
        ]

        winners = [
            book
            for book in matches
            if book["distinction"] == "winner"
        ]

        honors = [
            book
            for book in matches
            if book["distinction"] == "honor"
        ]

        print(
            f"\n{year}: "
            f"{len(winners)} winner(s), "
            f"{len(honors)} honor(s)"
        )

        for book in matches:
            print(
                f"  {book['distinction']} "
                f"| {book['title']}"
            )

    print(
        f"\nSaved: {OUTPUT_PATH}"
    )

    print(
        f"Saved: {REVIEW_PATH}"
    )


if __name__ == "__main__":
    main()
