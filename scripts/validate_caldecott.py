
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / "data" / "caldecott_books.json"
OUTPUT = ROOT / "data" / "caldecott_validation.json"

START_YEAR = 1938
END_YEAR = 2026


def normalize(text):
    return re.sub(r"\s+", " ", str(text).casefold()).strip()


def main():
    records = json.loads(INPUT.read_text(encoding="utf-8"))
    issues = []
    by_year = defaultdict(list)
    seen = set()

    for index, book in enumerate(records, start=1):
        year = book.get("award_year")
        title = str(book.get("title") or "").strip()
        distinction = book.get("distinction")

        def flag(reason):
            issues.append({
                "record": index,
                "year": year,
                "title": title,
                "reason": reason,
            })

        if not title:
            flag("Missing title")

        if type(year) is not int or not START_YEAR <= year <= END_YEAR:
            flag("Invalid award year")

        if distinction not in ("winner", "honor"):
            flag("Invalid distinction")

        if len(title) > 180:
            flag("Unusually long title; check merged entries")

        if re.search(
            r"\b(?:illustrated|written|illus\.)\s+by\b",
            title,
            re.IGNORECASE,
        ):
            flag("Creator credit appears in title")

        key = (year, distinction, normalize(title))

        if key in seen:
            flag("Possible duplicate")

        seen.add(key)

        if type(year) is int:
            by_year[year].append(book)

    for year, books in sorted(by_year.items()):
        winners = sum(
            book.get("distinction") == "winner"
            for book in books
        )

        if winners != 1:
            issues.append({
                "record": None,
                "year": year,
                "title": None,
                "reason": f"Expected 1 winner, found {winners}",
            })

    missing_years = sorted(
        set(range(START_YEAR, END_YEAR + 1))
        - set(by_year)
    )

    print("\nCALDECOTT VALIDATION")
    print("=" * 45)
    print(f"Total extracted records: {len(records)}")
    print(f"Award years represented: {len(by_year)}")
    print(f"Validation flags: {len(issues)}")

    print("\nRecords by year:")
    for year, books in sorted(by_year.items(), reverse=True):
        counts = Counter(
            book.get("distinction") for book in books
        )
        print(
            f"{year}: "
            f"{counts['winner']} winner(s), "
            f"{counts['honor']} honor(s)"
        )

    print("\nMissing years:")
    print(missing_years if missing_years else "None")

    print("\nValidation flags:")
    if not issues:
        print("No validation flags found.")

    for issue in issues[:30]:
        print(
            f"{issue['year']} | "
            f"{issue['title']} | "
            f"{issue['reason']}"
        )

    OUTPUT.write_text(
        json.dumps(issues, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    print(f"\nSaved: {OUTPUT}")


if __name__ == "__main__":
    main()
