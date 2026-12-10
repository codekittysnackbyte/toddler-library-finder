#!/usr/bin/env python3
"""Finalize reviewed children's book award matches without modifying source data.

Run from the toddler-library-finder project root:
    python scripts/finalize_awards.py

Inputs (data/award_consolidation/):
    canonical_books.json, book_awards.json, match_review.csv,
    match_review_confirmed.csv

Outputs (data/award_consolidation/finalized/):
    books.json, book_awards.json, finalization_report.json,
    book_id_mapping.json, unresolved_matches.json

Uses Python's standard library only. Never writes to SQLite or ChromaDB.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

DECISIONS = {"merge", "keep_separate", "needs_research"}
REQUIRED_CSV_COLUMNS = {
    "record_id_a", "record_id_b", "provisional_book_id_a",
    "provisional_book_id_b", "review_decision",
}


def load_json(path: Path):
    if not path.is_file():
        raise FileNotFoundError(f"Required file not found: {path}")
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, value):
    with path.open("w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write("\n")


def read_csv(path: Path):
    if not path.is_file():
        raise FileNotFoundError(f"Required file not found: {path}")
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not REQUIRED_CSV_COLUMNS.issubset(set(reader.fieldnames or [])):
            missing = sorted(REQUIRED_CSV_COLUMNS - set(reader.fieldnames or []))
            raise ValueError(f"{path}: missing CSV columns: {missing}")
        return list(reader)


def pair_key(a: str, b: str):
    if not a or not b or a == b:
        raise ValueError(f"Invalid record pair: {a!r}, {b!r}")
    return tuple(sorted((a, b)))


class UnionFind:
    def __init__(self, ids):
        self.parent = {i: i for i in ids}

    def root(self, item):
        if item not in self.parent:
            raise ValueError(f"Unknown provisional book ID: {item}")
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def union(self, a, b):
        a, b = self.root(a), self.root(b)
        if a != b:
            self.parent[max(a, b)] = min(a, b)


def source_record_id_map(books):
    record_to_book = {}
    for book in books:
        bid = book.get("provisional_book_id")
        if not isinstance(bid, str) or not bid:
            raise ValueError("Every canonical book needs a provisional_book_id")
        ids = book.get("source_record_ids")
        if not isinstance(ids, list) or not ids:
            raise ValueError(f"{bid}: source_record_ids must be a nonempty list")
        for rid in ids:
            if rid in record_to_book:
                raise ValueError(f"Source record {rid} assigned to multiple canonical books")
            record_to_book[rid] = bid
    return record_to_book


def validate_review_rows(review_rows, confirmed_rows, record_to_book):
    """Verify every reviewed candidate is represented once, with valid IDs/decisions."""
    original = {}
    for row in review_rows:
        key = pair_key(row["record_id_a"], row["record_id_b"])
        if key in original:
            raise ValueError(f"Duplicate pair in match_review.csv: {key}")
        original[key] = row
    confirmed = {}
    for row in confirmed_rows:
        key = pair_key(row["record_id_a"], row["record_id_b"])
        if key in confirmed:
            raise ValueError(f"Duplicate pair in confirmed CSV: {key}")
        decision = (row.get("review_decision") or "").strip().lower()
        if decision not in DECISIONS:
            raise ValueError(f"Pair {key}: invalid/missing review_decision {decision!r}")
        for suffix in ("a", "b"):
            rid = row[f"record_id_{suffix}"].strip()
            expected = record_to_book.get(rid)
            actual = (row[f"provisional_book_id_{suffix}"] or "").strip()
            if expected is None or expected != actual:
                raise ValueError(f"Pair {key}: {rid} has book ID {actual!r}; expected {expected!r}")
        confirmed[key] = row
    missing = sorted(set(original) - set(confirmed))
    extra = sorted(set(confirmed) - set(original))
    if missing or extra:
        raise ValueError(f"Confirmed CSV must cover precisely the original review pairs. Missing: {missing}; extra: {extra}")
    return confirmed


def assert_no_forbidden_merges(uf, keep_separate, context):
    conflicts = [p for p in keep_separate if uf.root(p[0]) == uf.root(p[1])]
    if conflicts:
        details = "; ".join(f"{a} vs {b}" for a, b in conflicts[:8])
        raise ValueError(f"{context}: merge decisions contradict keep_separate: {details}")


def finalize(input_dir: Path, output_dir: Path, confirmed_csv: Path, allow_unresolved: bool = False):
    books = load_json(input_dir / "canonical_books.json")
    awards = load_json(input_dir / "book_awards.json")
    if not isinstance(books, list) or not isinstance(awards, list):
        raise ValueError("canonical_books.json and book_awards.json must contain JSON arrays")
    original_review = read_csv(input_dir / "match_review.csv")
    confirmed_rows = read_csv(confirmed_csv)

    book_by_id = {}
    for b in books:
        bid = b["provisional_book_id"]
        if bid in book_by_id:
            raise ValueError(f"Duplicate provisional book ID: {bid}")
        book_by_id[bid] = b
    record_to_book = source_record_id_map(books)
    confirmed = validate_review_rows(original_review, confirmed_rows, record_to_book)

    # Every award recognition must point to exactly one known original record.
    award_record_ids = []
    for a in awards:
        rid = a.get("record_id")
        if rid not in record_to_book:
            raise ValueError(f"Unknown record_id in book_awards.json: {rid}")
        if a.get("provisional_book_id") != record_to_book[rid]:
            raise ValueError(f"Award {rid} has inconsistent provisional_book_id")
        award_record_ids.append(rid)
    if len(award_record_ids) != len(set(award_record_ids)):
        raise ValueError("Duplicate record_id in book_awards.json")
    if set(award_record_ids) != set(record_to_book):
        raise ValueError("Mismatch between canonical_books source_record_ids and book_awards record_ids")

    merges = []
    keep_separate = []
    unresolved = []
    for row in confirmed.values():
        a, b = record_to_book[row["record_id_a"]], record_to_book[row["record_id_b"]]
        decision = row["review_decision"].strip().lower()
        if decision == "merge":
            merges.append((a, b, row))
        elif decision == "keep_separate":
            keep_separate.append((a, b, row))
        else:
            unresolved.append(row)
    if unresolved and not allow_unresolved:
        raise ValueError(f"{len(unresolved)} pairs still need research. Resolve them or pass --allow-unresolved")

    uf = UnionFind(book_by_id)
    assert_no_forbidden_merges(uf, keep_separate, "Initial data")
    for a, b, row in merges:
        uf.union(a, b)
        assert_no_forbidden_merges(uf, keep_separate, f"After merge {row['record_id_a']} / {row['record_id_b']}")

    clusters = defaultdict(list)
    for bid in sorted(book_by_id):
        clusters[uf.root(bid)].append(bid)
    sorted_clusters = sorted(clusters.values(), key=lambda g: min(g))
    old_to_final = {}
    finalized_books = []
    for index, group in enumerate(sorted_clusters, 1):
        final_id = f"AWF{index:05d}"
        for old_id in group:
            old_to_final[old_id] = final_id
        candidates = [book_by_id[old_id] for old_id in group]
        chosen = max(candidates, key=lambda b: (
            bool(b.get("author")),
            bool(b.get("publication_year")),
            len(str(b.get("title") or "")),
        ))
        source_ids = sorted({rid for b in candidates for rid in b["source_record_ids"]})
        source_awards = sorted({award for b in candidates for award in b.get("source_awards", [])})
        title_variants = sorted({str(b["title"]) for b in candidates if b.get("title")})
        author_variants = sorted({str(b["author"]) for b in candidates if b.get("author")})
        year_variants = sorted({b["publication_year"] for b in candidates if b.get("publication_year") is not None}, key=str)
        finalized_books.append({
            "book_id": final_id,
            "title": chosen.get("title"),
            "normalized_title": chosen.get("normalized_title"),
            "author": chosen.get("author"),
            "publication_year": chosen.get("publication_year"),
            "title_variants": title_variants,
            "author_variants": author_variants,
            "publication_year_variants": year_variants,
            "source_awards": source_awards,
            "source_record_ids": source_ids,
            "source_record_count": len(source_ids),
            "prior_provisional_book_ids": group,
            "needs_metadata_enrichment": len(author_variants) == 0,
            "needs_edition_review": len(author_variants) > 1 or len(year_variants) > 1,
        })

    finalized_awards = []
    for award in awards:
        out = dict(award)  # keep full original source_record and all recognition fields
        out["book_id"] = old_to_final[award["provisional_book_id"]]
        out.pop("provisional_book_id", None)
        finalized_awards.append(out)

    # Invariants: all recognitions and source-record IDs survive, once each.
    final_record_ids = [rid for b in finalized_books for rid in b["source_record_ids"]]
    if len(final_record_ids) != len(set(final_record_ids)) or set(final_record_ids) != set(award_record_ids):
        raise AssertionError("Source record preservation check failed")
    if len(finalized_awards) != len(awards):
        raise AssertionError("Award recognition count changed")
    if {a["book_id"] for a in finalized_awards} - {b["book_id"] for b in finalized_books}:
        raise AssertionError("Award recognition refers to nonexistent final book")
    for a, b, row in keep_separate:
        if old_to_final[a] == old_to_final[b]:
            raise AssertionError(f"Keep-separate decision violated: {row}")

    report = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "input_award_records": len(awards),
        "input_provisional_books": len(books),
        "review_pairs": len(confirmed),
        "confirmed_merge_pairs": len(merges),
        "confirmed_keep_separate_pairs": len(keep_separate),
        "unresolved_pairs": len(unresolved),
        "additional_books_collapsed": len(books) - len(finalized_books),
        "final_unique_books": len(finalized_books),
        "final_award_recognitions": len(finalized_awards),
        "books_with_multiple_award_sources": sum(len(b["source_awards"]) > 1 for b in finalized_books),
        "books_needing_edition_or_contributor_review": sum(b["needs_edition_review"] for b in finalized_books),
        "recognitions_by_award": dict(sorted(Counter(a["award_key"] for a in finalized_awards).items())),
        "checks": {
            "all_source_records_preserved": True,
            "all_award_recognitions_preserved": True,
            "all_keep_separate_constraints_respected": True,
            "confirmed_csv_matches_original_review": True,
        },
        "notes": [
            "Final book IDs are local export IDs; plan stable database IDs during import.",
            "Merging is at provisional work level; distinct editions/adaptations remain in source_record.",
            "Source titles, contributors, and publication years are preserved as variants.",
            "This script does not write to SQLite or ChromaDB.",
        ],
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    save_json(output_dir / "books.json", finalized_books)
    save_json(output_dir / "book_awards.json", finalized_awards)
    save_json(output_dir / "book_id_mapping.json", old_to_final)
    save_json(output_dir / "unresolved_matches.json", unresolved)
    save_json(output_dir / "finalization_report.json", report)
    print("AWARD FINALIZATION")
    for key in ("input_award_records", "input_provisional_books", "review_pairs",
                "confirmed_merge_pairs", "confirmed_keep_separate_pairs", "unresolved_pairs",
                "additional_books_collapsed", "final_unique_books", "final_award_recognitions",
                "books_with_multiple_award_sources"):
        print(f"{key}: {report[key]}")
    print(f"Outputs: {output_dir}")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    root = Path(__file__).resolve().parents[1]
    parser.add_argument("--input-dir", type=Path, default=root / "data" / "award_consolidation")
    parser.add_argument("--confirmed-csv", type=Path, default=None)
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--allow-unresolved", action="store_true", help="Export with unresolved pairs (not recommended for import)")
    args = parser.parse_args()
    input_dir = args.input_dir.resolve()
    finalize(input_dir, (args.output_dir or input_dir / "finalized").resolve(),
             (args.confirmed_csv or input_dir / "match_review_confirmed.csv").resolve(),
             args.allow_unresolved)


if __name__ == "__main__":
    main()
