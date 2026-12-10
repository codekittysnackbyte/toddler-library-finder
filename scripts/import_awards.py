#!/usr/bin/env python3
"""Import finalized children's-book awards into existing SQLite catalog.

Run from project root:
  python scripts/import_awards.py --dry-run
  python scripts/import_awards.py --apply

Inputs: data/books.db; data/award_consolidation/finalized/{books,book_awards}.json;
        data/award_consolidation/import_preview/{import_plan.json,exact_matches.csv,review_matches.csv}
No network calls, no ChromaDB changes. --apply creates a verified SQLite backup first.
Requires Python 3.10+; standard library only.
"""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
import re
import sqlite3
import sys
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

EXPECTED = {'curriculum': 211, 'awards': 1116, 'recognitions': 1192, 'exact': 7, 'review': 8, 'new': 1101, 'total': 1312}

def read_json(path):
    with path.open(encoding='utf-8') as f: return json.load(f)

def read_csv(path):
    with path.open(encoding='utf-8-sig', newline='') as f: return list(csv.DictReader(f))

def normalize(value):
    s = unicodedata.normalize('NFKD', str(value or '')).casefold()
    s = ''.join(c for c in s if not unicodedata.combining(c))
    s = s.replace('&', ' and ')
    return ' '.join(re.sub(r'[^\w\s]', ' ', s).split())

def person(value):
    s = str(value or '').strip()
    if s.count(',') == 1:
        a,b = [v.strip() for v in s.split(',',1)]
        if a and b: s = b+' '+a
    return normalize(s)

def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024), b''): h.update(chunk)
    return h.hexdigest()

def require(condition, message):
    if not condition: raise ValueError(message)

def open_readonly(path):
    uri='file:'+quote(str(path.resolve()),safe='/')+'?mode=ro'
    c=sqlite3.connect(uri,uri=True)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA query_only=ON')
    return c

def schema(conn):
    ddl = '''
    CREATE TABLE IF NOT EXISTS award_import_books (
      award_book_id TEXT PRIMARY KEY,
      book_id INTEGER NOT NULL UNIQUE REFERENCES books(id),
      title_at_import TEXT NOT NULL,
      author_at_import TEXT,
      source_payload_json TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS awards (
      award_key TEXT PRIMARY KEY,
      display_name TEXT
    );
    CREATE TABLE IF NOT EXISTS book_awards (
      record_id TEXT PRIMARY KEY,
      book_id INTEGER NOT NULL REFERENCES books(id),
      award_book_id TEXT NOT NULL REFERENCES award_import_books(award_book_id),
      award_key TEXT NOT NULL REFERENCES awards(award_key),
      recognition_year TEXT,
      recognition_type TEXT,
      source_payload_json TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_book_awards_book ON book_awards(book_id);
    CREATE INDEX IF NOT EXISTS idx_book_awards_award ON book_awards(award_key);
    CREATE TABLE IF NOT EXISTS book_metadata (
      book_id INTEGER PRIMARY KEY REFERENCES books(id),
      provider TEXT,
      provider_record_id TEXT,
      description TEXT,
      publication_date TEXT,
      page_count INTEGER,
      source_payload_json TEXT,
      fetched_at_utc TEXT
    );
    CREATE TABLE IF NOT EXISTS book_identifiers (
      book_id INTEGER NOT NULL REFERENCES books(id),
      identifier_type TEXT NOT NULL,
      identifier_value TEXT NOT NULL,
      provider TEXT NOT NULL,
      PRIMARY KEY(book_id,identifier_type,identifier_value,provider)
    );
    CREATE TABLE IF NOT EXISTS contributors (
      id INTEGER PRIMARY KEY,
      name TEXT NOT NULL,
      name_key TEXT NOT NULL UNIQUE
    );
    CREATE TABLE IF NOT EXISTS book_contributors (
      book_id INTEGER NOT NULL REFERENCES books(id),
      contributor_id INTEGER NOT NULL REFERENCES contributors(id),
      role TEXT NOT NULL,
      source TEXT NOT NULL,
      PRIMARY KEY(book_id,contributor_id,role,source)
    );
    '''
    for statement in ddl.split(';'):
        if statement.strip(): conn.execute(statement)

def get_award_key(a):
    v=a.get('award_key')
    require(isinstance(v,str) and v.strip(),f"Missing award_key for {a.get('record_id')}")
    return v.strip()

def recognition_year(a):
    for k in ('award_year','year','recognition_year'):
        if a.get(k) is not None: return str(a[k])
    return None

def recognition_type(a):
    for k in ('recognition','award_level','distinction','result','status'):
        if a.get(k) is not None: return str(a[k])
    return None

def make_plan(root,db,final_dir,preview_dir,strict):
    paths={
      'books':final_dir/'books.json', 'recognitions':final_dir/'book_awards.json',
      'plan':preview_dir/'import_plan.json', 'exact':preview_dir/'exact_matches.csv',
      'review':preview_dir/'review_matches.csv'
    }
    for k,p in paths.items(): require(p.is_file(),f'Missing {k}: {p}')
    require(db.is_file(),f'Missing database: {db}')
    books=read_json(paths['books']); awards=read_json(paths['recognitions']); plan=read_json(paths['plan'])
    exact=read_csv(paths['exact']); review=read_csv(paths['review'])
    require(all(isinstance(x,list) for x in (books,awards,plan)),'JSON inputs must be arrays')
    book_by_id={b['book_id']:b for b in books}
    require(len(book_by_id)==len(books),'Duplicate finalized award book IDs')
    require(len({a['record_id'] for a in awards})==len(awards),'Duplicate recognition record IDs')
    require({a['book_id'] for a in awards}==set(book_by_id),'Recognition book IDs mismatch finalized books')
    require({p['award_book_id'] for p in plan}==set(book_by_id),'Preview plan does not cover finalized books')
    require(len(plan)==len(books),'Duplicate award book IDs in import plan')
    require(len(exact)==len({r['award_book_id'] for r in exact}),'Duplicate exact match rows')
    require(len(review)==len({r['award_book_id'] for r in review}),'Review CSV must contain exactly one candidate per award book')
    require({r['award_book_id'] for r in exact}.isdisjoint({r['award_book_id'] for r in review}),'Exact/review overlap')
    status={p['award_book_id']:p['status'] for p in plan}
    require(all(status.get(r['award_book_id'])=='exact_match' for r in exact),'Exact CSV disagrees with preview plan')
    require(all(status.get(r['award_book_id'])=='review' for r in review),'Review CSV disagrees with preview plan')
    require({r['award_book_id'] for r in exact}=={k for k,v in status.items() if v=='exact_match'},'Missing exact match rows')
    require({r['award_book_id'] for r in review}=={k for k,v in status.items() if v=='review'},'Missing review match rows')
    require(all(v in ('exact_match','review','new_book') for v in status.values()),'Unknown preview status')
    require(all(str(r.get('review_decision','')).strip().casefold()=='merge' for r in review),
            'All review_matches.csv rows must explicitly have review_decision=merge; do not rely on recommendations')
    mapping={}
    for row in exact+review:
        aid=row['award_book_id']; dbid=int(row['sqlite_book_id'])
        p=next(p for p in plan if p['award_book_id']==aid)
        require(any(int(m['sqlite_book_id'])==dbid for m in p['candidate_matches']),f'Match not in original preview: {aid}')
        mapping[aid]=dbid
    require(len(set(mapping.values()))==len(mapping),'Multiple award works map to same existing SQLite book')
    with open_readonly(db) as conn:
        require(conn.execute('PRAGMA quick_check').fetchone()[0]=='ok','Database quick_check failed')
        existing={r['id']:dict(r) for r in conn.execute('SELECT id,title,author,title_key,author_key FROM books')}
        current_awards=conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='award_import_books'").fetchone()
        if current_awards:
            old={r['award_book_id']:r['book_id'] for r in conn.execute('SELECT award_book_id,book_id FROM award_import_books')}
        else: old={}
    require(set(mapping.values()).issubset(existing),'One or more confirmed SQLite IDs no longer exist')
    for row in exact+review:
        r=existing[int(row['sqlite_book_id'])]
        require(r['title']==row['sqlite_title'] and r['author']==row['sqlite_author'],
                f"SQLite row changed since preview: {row['award_book_id']}")
        require(normalize(row['award_title'])==normalize(book_by_id[row['award_book_id']]['title']),
                f"Finalized title changed since preview: {row['award_book_id']}")
    for row in exact:
        b=book_by_id[row['award_book_id']]; r=existing[int(row['sqlite_book_id'])]
        require(normalize(b['title'])==normalize(r['title']) or normalize(r['title']) in [normalize(t) for t in b.get('title_variants',[])],
                f"Exact title mismatch: {row['award_book_id']}")
        require(person(r['author']) in {person(x) for x in [b.get('author')]+(b.get('author_variants') or [])},
                f"Exact author mismatch: {row['award_book_id']}")
    require(not old or set(old)==set(book_by_id),'Existing import is incomplete or from a different finalized dataset')
    require(not old or all(old[a]==dbid for a,dbid in mapping.items()),'Existing import mapping conflicts with confirmed CSV')
    expected_new=len(books)-len(mapping)
    counts=Counter(status.values())
    if strict:
        require(len(existing)==EXPECTED['curriculum'] or bool(old),f"Expected {EXPECTED['curriculum']} original books, found {len(existing)}")
        require(len(books)==EXPECTED['awards'] and len(awards)==EXPECTED['recognitions'],'Unexpected award input counts')
        require(counts==Counter({'exact_match':7,'review':8,'new_book':1101}),'Preview counts differ from confirmed run')
        require(expected_new==EXPECTED['new'],'Unexpected new-book count')
    # Ensure future books won't violate UNIQUE(title_key,author_key).
    seen={(r['title_key'],r['author_key']) for r in existing.values()}
    for b in books:
        aid=b['book_id']
        if aid in mapping or aid in old: continue
        title_key=normalize(b['title'])
        # Unique placeholder prevents distinct no-author works from being collapsed.
        author_key=person(b.get('author')) or f'unknown_author_{aid.casefold()}'
        require(title_key,f'Empty title for {aid}')
        require((title_key,author_key) not in seen,
                f'UNIQUE(title_key,author_key) collision for {aid}; review required before import')
        seen.add((title_key,author_key))
    return books,awards,mapping,existing,old,paths,counts

def backup_sqlite(db):
    dest=db.with_name(db.stem+'.pre_awards_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')+db.suffix)
    require(not dest.exists(),'Backup path already exists')
    source=sqlite3.connect(str(db))
    target=sqlite3.connect(str(dest))
    try:
        source.backup(target)
        require(target.execute('PRAGMA quick_check').fetchone()[0]=='ok','Backup integrity check failed')
    finally:
        target.close(); source.close()
    return dest

def apply(db,books,awards,mapping,old):
    conn=sqlite3.connect(str(db),isolation_level=None)
    conn.execute('PRAGMA foreign_keys=ON')
    try:
        conn.execute('BEGIN IMMEDIATE')
        schema(conn)
        for b in books:
            aid=b['book_id']; title=str(b['title']).strip(); author=str(b.get('author') or '').strip()
            if aid in old:
                bid=old[aid]
            elif aid in mapping:
                bid=mapping[aid]
            else:
                author_key=person(author) or f'unknown_author_{aid.casefold()}'
                # books.author is NOT NULL; blank string represents unknown and is not an attribution.
                cursor=conn.execute('''INSERT INTO books(title,author,title_key,author_key)
                                       VALUES(?,?,?,?)''',(title,author,normalize(title),author_key))
                bid=cursor.lastrowid
            payload=json.dumps(b,ensure_ascii=False,sort_keys=True)
            conn.execute('''INSERT INTO award_import_books(award_book_id,book_id,title_at_import,author_at_import,source_payload_json)
                            VALUES(?,?,?,?,?) ON CONFLICT(award_book_id) DO NOTHING''',
                         (aid,bid,title,author,payload))
            row=conn.execute('SELECT book_id,source_payload_json FROM award_import_books WHERE award_book_id=?',(aid,)).fetchone()
            require(row[0]==bid and row[1]==payload,f'Existing imported book differs: {aid}')
        by_aid={r[0]:r[1] for r in conn.execute('SELECT award_book_id,book_id FROM award_import_books')}
        for a in awards:
            key=get_award_key(a)
            conn.execute('INSERT OR IGNORE INTO awards(award_key) VALUES(?)',(key,))
            payload=json.dumps(a,ensure_ascii=False,sort_keys=True)
            conn.execute('''INSERT INTO book_awards(record_id,book_id,award_book_id,award_key,recognition_year,recognition_type,source_payload_json)
                            VALUES(?,?,?,?,?,?,?) ON CONFLICT(record_id) DO NOTHING''',
                         (a['record_id'],by_aid[a['book_id']],a['book_id'],key,recognition_year(a),recognition_type(a),payload))
            row=conn.execute('SELECT book_id,award_book_id,award_key,source_payload_json FROM book_awards WHERE record_id=?',(a['record_id'],)).fetchone()
            require(tuple(row)==(by_aid[a['book_id']],a['book_id'],key,payload),f'Existing recognition differs: {a["record_id"]}')
        require(conn.execute('SELECT COUNT(*) FROM award_import_books').fetchone()[0]==len(books),'Imported book count mismatch')
        require(conn.execute('SELECT COUNT(*) FROM book_awards').fetchone()[0]==len(awards),'Recognition count mismatch')
        require(conn.execute('PRAGMA foreign_key_check').fetchall()==[],'Foreign key violations')
        require(conn.execute('PRAGMA quick_check').fetchone()[0]=='ok','Integrity check failed')
        conn.execute('COMMIT')
    except BaseException:
        if conn.in_transaction: conn.execute('ROLLBACK')
        raise
    finally: conn.close()

def main():
    root=Path(__file__).resolve().parents[1]
    p=argparse.ArgumentParser(description=__doc__)
    mode=p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--dry-run',action='store_true')
    mode.add_argument('--apply',action='store_true')
    p.add_argument('--db',type=Path,default=root/'data/books.db')
    p.add_argument('--finalized-dir',type=Path,default=root/'data/award_consolidation/finalized')
    p.add_argument('--preview-dir',type=Path,default=root/'data/award_consolidation/import_preview')
    p.add_argument('--no-strict-counts',action='store_true',help='For testing different datasets only')
    args=p.parse_args()
    try:
        books,awards,mapping,existing,old,paths,counts=make_plan(root,args.db,args.finalized_dir,args.preview_dir,not args.no_strict_counts)
        expected_total=len(existing)+(len(books)-len(mapping)) if not old else len(existing)
        print('AWARD IMPORT VALIDATION')
        print('existing_sqlite_books:',len(existing))
        print('finalized_award_books:',len(books))
        print('confirmed_exact_matches:',counts['exact_match'])
        print('confirmed_review_matches:',counts['review'])
        print('new_award_books:',len(books)-len(mapping))
        print('award_recognitions:',len(awards))
        print('expected_total_books:',expected_total)
        print('existing_import_detected:',bool(old))
        if args.dry_run:
            print('MODE: DRY RUN — database unchanged')
            print('Input fingerprints:')
            for name,path in paths.items(): print(f'  {name}: {sha(path)}')
            return 0
        backup=backup_sqlite(args.db)
        print('BACKUP:',backup)
        apply(args.db,books,awards,mapping,old)
        with open_readonly(args.db) as conn:
            actual=conn.execute('SELECT COUNT(*) FROM books').fetchone()[0]
            recognitions=conn.execute('SELECT COUNT(*) FROM book_awards').fetchone()[0]
            sources=conn.execute('SELECT COUNT(*) FROM book_sources').fetchone()[0]
        require(actual==expected_total,f'Unexpected total book count after commit: {actual} != {expected_total}')
        print('IMPORT SUCCESS')
        print('books:',actual,'recognitions:',recognitions,'curriculum_source_rows:',sources)
        print('ChromaDB unchanged. Backup retained:',backup)
        return 0
    except Exception as exc:
        print('IMPORT STOPPED:',exc,file=sys.stderr)
        return 1

if __name__=='__main__': sys.exit(main())
