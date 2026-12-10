#!/usr/bin/env python3
"""Trace missing book authors to award PDFs and prepare safe bulk corrections.

Read-only by default. --apply uses only rows marked APPROVE in the exported CSV.
Run: python scripts/recover_award_authors.py
Then review data/award_author_recovery/author_recovery.csv, set decision=APPROVE.
Run: python scripts/recover_award_authors.py --apply
"""
import argparse, csv, json, sqlite3, re, shutil
from pathlib import Path
from collections import defaultdict, Counter
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parent.parent
FIELDS = ['book_id','title','current_author','proposed_author','decision','status','source_award','source_pdf','source_pages','source_record_ids','original_author_credits','original_illustrator_credits','notes']

def clean(v): return ' '.join(str(v or '').split())
def norm(v): return re.sub(r'[^\w]+',' ',clean(v).casefold()).strip()
def parse(s):
    try: return json.loads(s or '{}')
    except (ValueError,TypeError): return {}
def val(v):
    if isinstance(v,str): return clean(v)
    return ''

def collect(conn):
    missing = conn.execute("SELECT id,title,author FROM books WHERE trim(coalesce(author,''))='' ORDER BY id").fetchall()
    result=[]
    for b in missing:
        awards=conn.execute('SELECT record_id,award_key,source_payload_json FROM book_awards WHERE book_id=? ORDER BY award_key,record_id',(b['id'],)).fetchall()
        credits=defaultdict(list); pdfs=defaultdict(set); pages=defaultdict(set); record_ids=[]; illustrators=set(); author_names=set()
        for a in awards:
            p=parse(a['source_payload_json']); orig=p.get('source_record') or {}
            if not isinstance(orig,dict): orig={}
            award=clean(a['award_key']); pdf=clean(p.get('source_pdf') or orig.get('source_pdf'))
            page=p.get('source_page') if p.get('source_page') is not None else orig.get('source_page')
            if pdf: pdfs[award].add(pdf)
            if page is not None and clean(page): pages[award].add(str(page))
            record_ids.append(a['record_id'])
            for k in ('author','writer','written_by'):
                name=val(orig.get(k))
                if name: author_names.add(name); credits[award].append(f'{k}: {name}')
            for k in ('illustrator','illustrated_by','artwork_by'):
                name=val(orig.get(k))
                if name: illustrators.add(name)
        unique={norm(a) for a in author_names}
        if len(unique)==1 and author_names:
            proposed=sorted(author_names,key=lambda x:(-len(x),x))[0]; status='SINGLE_SOURCE_AUTHOR'
        elif len(unique)>1:
            proposed=''; status='CONFLICTING_SOURCE_AUTHORS'
        elif awards:
            proposed=''; status='NO_EXPLICIT_AUTHOR_IN_AWARD_RECORD'
        else:
            proposed=''; status='NO_AWARD_PROVENANCE'
        result.append(dict(book_id=b['id'],title=b['title'],current_author=b['author'],proposed_author=proposed,decision='',status=status,
            source_award=' | '.join(sorted({clean(a['award_key']) for a in awards})),
            source_pdf=' | '.join(f'{k}: {", ".join(sorted(v))}' for k,v in sorted(pdfs.items())),
            source_pages=' | '.join(f'{k}: {", ".join(sorted(v,key=lambda x:(not x.isdigit(),int(x) if x.isdigit() else x)))}' for k,v in sorted(pages.items())),
            source_record_ids=' | '.join(record_ids),original_author_credits=' | '.join(sorted(author_names)),
            original_illustrator_credits=' | '.join(sorted(illustrators)),notes=''))
    return result

def write_csv(path,rows):
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=FIELDS); w.writeheader(); w.writerows(rows)

def apply(db,report):
    if not report.exists(): raise SystemExit('Review CSV missing. Run without --apply first.')
    with report.open(encoding='utf-8-sig',newline='') as f: rows=list(csv.DictReader(f))
    approved=[r for r in rows if clean(r.get('decision')).upper()=='APPROVE']
    if not approved:
        print('No APPROVE rows; no database changes.'); return
    for r in approved:
        if r['status']!='SINGLE_SOURCE_AUTHOR' or not clean(r['proposed_author']):
            raise SystemExit(f"Refusing unverified approval for book {r['book_id']}")
    backup=db.with_name(db.stem+'.before_author_recovery_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+db.suffix)
    # SQLite online backup handles WAL mode safely.
    src=sqlite3.connect(f'file:{db}?mode=ro',uri=True); dest=sqlite3.connect(backup)
    try: src.backup(dest)
    finally: src.close(); dest.close()
    conn=sqlite3.connect(db); conn.execute('PRAGMA foreign_keys=ON')
    try:
        conn.execute('BEGIN IMMEDIATE')
        for r in approved:
            bid=int(r['book_id']); new=clean(r['proposed_author']); old=conn.execute('SELECT title,author FROM books WHERE id=?',(bid,)).fetchone()
            if old is None or old[0]!=r['title'] or clean(old[1]): raise ValueError(f'Book {bid} changed since export; aborting')
            # Respect existing UNIQUE(title_key,author_key) constraint; abort all if collision.
            key=norm(new)
            conn.execute('UPDATE books SET author=?,author_key=? WHERE id=?',(new,key,bid))
        if conn.execute('PRAGMA quick_check').fetchone()[0]!='ok': raise ValueError('SQLite quick_check failed')
        conn.commit(); print(f'Updated {len(approved)} authors. Backup: {backup}')
    except Exception:
        conn.rollback(); raise
    finally: conn.close()

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--db',type=Path,default=ROOT/'data/books.db'); ap.add_argument('--output',type=Path,default=ROOT/'data/award_author_recovery'); ap.add_argument('--apply',action='store_true'); args=ap.parse_args()
    if not args.db.is_file(): ap.error(f'Database not found: {args.db}')
    args.output.mkdir(parents=True,exist_ok=True); report=args.output/'author_recovery.csv'
    if args.apply: apply(args.db,report); return
    conn=sqlite3.connect(f'file:{args.db}?mode=ro',uri=True); conn.row_factory=sqlite3.Row
    try:
        rows=collect(conn); by_award=defaultdict(lambda:Counter())
        for r in rows:
            for award in r['source_award'].split(' | '):
                if award: by_award[award][r['status']]+=1
        summary={'missing_author_books':len(rows),'statuses':dict(Counter(r['status'] for r in rows)),
                 'by_award':{k:dict(v) for k,v in sorted(by_award.items())},
                 'note':'Award totals can overlap for books recognized by multiple awards. Source PDF fields are read from original award recognition payloads.'}
        write_csv(report,rows)
        (args.output/'summary.json').write_text(json.dumps(summary,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
        print(json.dumps(summary,indent=2,ensure_ascii=False)); print(f'CSV: {report}')
    finally: conn.close()
if __name__=='__main__': main()
