#!/usr/bin/env python3
"""Read-only audit of toddler-library-finder SQLite book and contributor coverage.

Run from project root: python scripts/audit_book_data.py
Writes JSON and CSV reports under data/book_data_audit; never modifies SQLite.
"""
import argparse
import csv
import json
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

UNKNOWN = {'', 'unknown', 'unknown author', 'author unknown', 'anonymous', 'n/a', 'na', 'none', 'null', 'not available', 'not listed', 'not provided', 'various'}

def missing(value):
    return value is None or str(value).strip().casefold() in UNKNOWN

def has_table(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None

def columns(conn, name):
    return {r['name'] for r in conn.execute(f'PRAGMA table_info("{name}")')}

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--db', type=Path, default=Path('data/books.db'))
    ap.add_argument('--output-dir', type=Path, default=Path('data/book_data_audit'))
    args = ap.parse_args()
    if not args.db.is_file():
        ap.error(f'Database not found: {args.db}')
    conn = sqlite3.connect(f'file:{args.db.resolve()}?mode=ro', uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA query_only=ON')
    try:
        if not has_table(conn, 'books'):
            raise SystemExit('Missing books table')
        book_cols = columns(conn, 'books')
        rows = [dict(r) for r in conn.execute('SELECT * FROM books ORDER BY id')]
        roles_by_book = {}
        role_counts = Counter()
        contributor_records = 0
        if has_table(conn, 'book_contributors') and has_table(conn, 'contributors'):
            q = '''SELECT bc.book_id, bc.role, c.name FROM book_contributors bc
                   JOIN contributors c ON c.id=bc.contributor_id'''
            for r in conn.execute(q):
                contributor_records += 1
                role = (r['role'] or '').strip().casefold()
                role_counts[role or '(blank)'] += 1
                roles_by_book.setdefault(r['book_id'], []).append({'role':role,'name':r['name']})
        def has_role(book_id, role_names):
            return any(x['role'] in role_names and not missing(x['name']) for x in roles_by_book.get(book_id, []))
        writer_roles = {'writer', 'author', 'written by', 'text', 'text by'}
        illustrator_roles = {'illustrator', 'illustration', 'illustrated by', 'illustrations by', 'artist'}
        def filled(row, field):
            return field in book_cols and not missing(row.get(field))
        metadata = {}
        if has_table(conn, 'book_metadata'):
            metadata = {r['book_id']:dict(r) for r in conn.execute('SELECT * FROM book_metadata')}
        fields = ['id','title','author','has_book_author','has_structured_writer','has_structured_illustrator','structured_contributors','isbn_present','description_present','age_min_present','age_max_present','metadata_description_present','metadata_page_count_present','metadata_publication_date_present','curriculum_source','award_source']
        curriculum_ids = set()
        award_ids = set()
        if has_table(conn, 'book_sources'):
            curriculum_ids = {r[0] for r in conn.execute('SELECT DISTINCT book_id FROM book_sources')}
        if has_table(conn, 'award_import_books'):
            award_ids = {r[0] for r in conn.execute('SELECT DISTINCT book_id FROM award_import_books')}
        audit = []
        for b in rows:
            bid=b['id']; m=metadata.get(bid, {})
            audit.append({
                'id':bid,'title':b.get('title',''),'author':b.get('author',''),
                'has_book_author':filled(b,'author'),
                'has_structured_writer':has_role(bid,writer_roles),
                'has_structured_illustrator':has_role(bid,illustrator_roles),
                'structured_contributors':'; '.join(f"{x['name']} ({x['role']})" for x in roles_by_book.get(bid,[])),
                'isbn_present':filled(b,'isbn'),'description_present':filled(b,'description'),
                'age_min_present':b.get('age_min') is not None,
                'age_max_present':b.get('age_max') is not None,
                'metadata_description_present':not missing(m.get('description')),
                'metadata_page_count_present':m.get('page_count') is not None,
                'metadata_publication_date_present':not missing(m.get('publication_date')),
                'curriculum_source':bid in curriculum_ids,'award_source':bid in award_ids
            })
        n=len(audit)
        def count(key):return sum(bool(x[key]) for x in audit)
        report={
            'generated_utc':datetime.now(timezone.utc).isoformat(),
            'database':str(args.db.resolve()),
            'integrity_check':conn.execute('PRAGMA quick_check').fetchone()[0],
            'total_books':n,
            'source_counts':{'curriculum_books':len(curriculum_ids),'award_books':len(award_ids),'both':len(curriculum_ids & award_ids)},
            'contributors':{
                'structured_contributor_rows':contributor_records,
                'structured_role_counts':dict(sorted(role_counts.items())),
                'books_with_any_structured_contributor':sum(bool(roles_by_book.get(x['id'])) for x in audit),
                'books_with_author_in_books_table':count('has_book_author'),
                'books_missing_author_in_books_table':n-count('has_book_author'),
                'books_with_explicit_structured_writer':count('has_structured_writer'),
                'books_without_explicit_structured_writer':n-count('has_structured_writer'),
                'books_with_explicit_structured_illustrator':count('has_structured_illustrator'),
                'books_without_explicit_structured_illustrator':n-count('has_structured_illustrator'),
                'note':'Absent structured roles mean not recorded in contributor tables; not proof that writers or illustrators are unknown.'
            },
            'metadata_coverage':{key:{'present':count(key),'missing':n-count(key)} for key in ['isbn_present','description_present','age_min_present','age_max_present','metadata_description_present','metadata_page_count_present','metadata_publication_date_present']},
            'missing_author_examples':[{'id':x['id'],'title':x['title']} for x in audit if not x['has_book_author']][:25],
            'tables_present':{t:has_table(conn,t) for t in ['books','book_sources','award_import_books','book_awards','contributors','book_contributors','book_metadata','book_identifiers']}
        }
    finally:
        conn.close()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir/'audit_summary.json').write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
    with (args.output_dir/'book_completeness.csv').open('w',newline='',encoding='utf-8-sig') as f:
        writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(audit)
    print('BOOK DATA QUALITY AUDIT (READ ONLY)')
    print('total_books:',n)
    print('missing_author:',report['contributors']['books_missing_author_in_books_table'])
    print('without_structured_writer:',report['contributors']['books_without_explicit_structured_writer'])
    print('without_structured_illustrator:',report['contributors']['books_without_explicit_structured_illustrator'])
    print('structured_contributor_rows:',contributor_records)
    print('missing_isbn:',n-count('isbn_present'))
    print('missing_book_description:',n-count('description_present'))
    print('missing_age_min:',n-count('age_min_present'))
    print('missing_age_max:',n-count('age_max_present'))
    print('output:',args.output_dir.resolve())

if __name__=='__main__':main()
