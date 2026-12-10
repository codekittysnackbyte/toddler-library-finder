
import json
import re
from collections import Counter, defaultdict
from pathlib import Path


# ==========================================
# 1. FILE PATHS
# ==========================================

ROOT = Path(__file__).resolve().parents[1]

INPUT = ROOT / "data" / "batchelder_books.json"
OUTPUT = ROOT / "data" / "batchelder_validation.json"


# ==========================================
# 2. VALIDATION SETTINGS
# ==========================================

AWARD_START_YEAR = 1968
AWARD_END_YEAR = 2026

VALID_DISTINCTIONS = {"winner", "honor"}

# Confirmed historical exceptions
EXPECTED_WINNERS = {
    1979: 2,
}


# ==========================================
# 3. NORMALIZE TEXT
# ==========================================

def normalize(value):
    return re.sub(
        r"\s+",
        " ",
        str(value).casefold()
    ).strip()


# ==========================================
# 4. VALIDATE EXTRACTED RECORDS
# ==========================================

def validate(records):

    issues = []
    by_year = defaultdict(list)
    seen = set()

    suspicious_patterns = [
        r"\bwritten(?: and illustrated)? by\b",
        r"\billustrated by\b",
        r"\btranslated by\b",
        r"\bpublished by\b",
        r"\bhonor books?\b",
        r"\bmedal winner\b",
    ]

    for index, book in enumerate(records, start=1):

        title = str(book.get("title") or "").strip()
        year = book.get("award_year")
        distinction = book.get("distinction")
        publisher = str(
            book.get("publisher") or ""
        ).strip()

        by_year[year].append(book)

        def flag(reason):
            issues.append({
                "record": index,
                "year": year,
                "title": title,
                "reason": reason,
            })

        # Check title
        if not title:
            flag("Missing title")

        # Check award year
        if (
            type(year) is not int
            or not AWARD_START_YEAR <= year <= AWARD_END_YEAR
        ):
            flag("Invalid award year")

        # Check distinction
        if distinction not in VALID_DISTINCTIONS:
            flag("Invalid distinction")

        # Check publisher
        if not publisher:
            flag("Missing publisher")

        # Check suspicious title text
        for pattern in suspicious_patterns:
            if re.search(pattern, title, re.IGNORECASE):
                flag(
                    f"Suspicious title text: {pattern}"
                )

        # Check duplicate award entries
        key = (
            year,
            distinction,
            normalize(title),
        )

        if key in seen:
            flag("Possible duplicate award record")

        seen.add(key)

    # ==========================================
    # 5. VALIDATE WINNERS BY YEAR
    # ==========================================

    for year, books in sorted(
        by_year.items(),
        key=lambda item: str(item[0])
    ):

        if type(year) is not int:
            continue

        winners = sum(
            book.get("distinction") == "winner"
            for book in books
        )

        expected = EXPECTED_WINNERS.get(year, 1)

        if winners != expected:
            issues.append({
                "record": None,
                "year": year,
                "title": None,
                "reason": (
                    f"Year has {winners} winners; "
                    f"expected {expected}"
                ),
            })

    return issues, by_year


# ==========================================
# 6. DISPLAY VALIDATION RESULTS
# ==========================================

def main():

    if not INPUT.exists():
        raise FileNotFoundError(
            f"Cannot find extracted records: {INPUT}"
        )

    records = json.loads(
        INPUT.read_text(encoding="utf-8")
    )

    if not isinstance(records, list):
        raise ValueError(
            "Expected a JSON list of book records."
        )

    issues, by_year = validate(records)

    print("\nBATCHELDER VALIDATION")
    print("=" * 45)

    print(
        f"Total extracted records: {len(records)}"
    )
    print(
        f"Award years represented: {len(by_year)}"
    )
    print(
        f"Validation flags: {len(issues)}"
    )

    print("\nRecords by year:")

    for year, books in sorted(
        by_year.items(),
        key=lambda item: str(item[0])
    ):

        counts = Counter(
            book.get("distinction")
            for book in books
        )

        print(
            f"{year}: "
            f"{counts['winner']} winner(s), "
            f"{counts['honor']} honor(s)"
        )

    print("\nFirst 20 validation flags:")

    if not issues:
        print("No validation flags found.")

    for issue in issues[:20]:
        print(
            f"Year {issue['year']} | "
            f"{issue['title']} | "
            f"{issue['reason']}"
        )

    # ==========================================
    # 7. SAVE VALIDATION REPORT
    # ==========================================

    OUTPUT.write_text(
        json.dumps(
            issues,
            indent=2,
            ensure_ascii=False
        ),
        encoding="utf-8",
    )

    print(
        f"\nSaved validation report: {OUTPUT}"
    )

    # Show years not represented in extraction
    missing_years = sorted(
        set(
            range(
                AWARD_START_YEAR,
                AWARD_END_YEAR + 1
            )
        ) - set(
            year for year in by_year
            if type(year) is int
        )
    )

    print("\nYears without extracted records:")
    print(
        missing_years if missing_years else "None"
    )

    print("\nValidation completed.")


# ==========================================
# 8. RUN SCRIPT
# ==========================================

if __name__ == "__main__":
    main()
