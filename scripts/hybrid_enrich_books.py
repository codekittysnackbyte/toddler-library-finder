#!/usr/bin/env python3
"""Google Books hybrid enrichment: strict automatic matches + review queue.

From project root:
  python scripts/hybrid_enrich_books.py --limit 30
  python scripts/hybrid_enrich_books.py --limit 30 --apply
  python scripts/hybrid_enrich_books.py --all
  python scripts/hybrid_enrich_books.py --all --apply
  python scripts/hybrid_enrich_books.py --pilot-csv data/google_books_pilot/all_candidates.csv

Default is read-only. --apply writes only strict approved metadata, with backup.
Never changes ChromaDB, titles, authors, or existing book descriptions.
"""
import argparse, csv, datetime as dt, hashlib, json, os, re, shutil, sqlite3, sys, time, urllib.parse
from collections import defaultdict
from pathlib import Path

ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/'scripts'))
try:
    from enrich_books import get_books, select_books, request_google, make_candidate, normalize, author_similarity
except ImportError as exc:
    raise SystemExit('Place enrich_books.py and hybrid_enrich_books.py together in scripts/: '+str(exc))

FIELDS=['book_id','catalog_title','catalog_author','google_volume_id','google_title','google_authors','score','title_similarity','author_similarity','completeness','published_date','page_count','description','identifiers','categories','publisher','language','preview_link','decision','reason']
WEIGHTS={'description':3,'identifiers':2,'google_authors':2,'categories':2,'publisher':1,'published_date':1,'page_count':1,'thumbnail':1,'language':1}

def filled(v):
    if v is None or v=='' or v==[]: return False
    if isinstance(v,str) and v.strip().lower() in ('n/a','unknown','none','null'): return False
    return True

def positive_pages(v):
    try: return int(v)>0
    except (TypeError,ValueError): return False

def completeness(c):
    return sum(w for k,w in WEIGHTS.items() if (positive_pages(c.get(k)) if k=='page_count' else filled(c.get(k))))

def date_key(value):
    s=str(value or '')
    if not re.fullmatch(r'\d{4}(?:-\d{2}(?:-\d{2})?)?',s): return (0,0,0)
    parts=[int(p) for p in s.split('-')]
    if not 1400<=parts[0]<=2100: return (0,0,0)
    if len(parts)>1 and not 1<=parts[1]<=12:return (0,0,0)
    if len(parts)>2 and not 1<=parts[2]<=31:return (0,0,0)
    return tuple((parts+[0,0])[:3])

def safe_json(v):
    if isinstance(v,str) and v.startswith(('[','{')):
        try:return json.loads(v)
        except ValueError:return v
    return v

def normalize_candidate(c):
    c=dict(c)
    for k in ('google_authors','identifiers','categories'):
        c[k]=safe_json(c.get(k)) or []
    for k in ('score','title_similarity','author_similarity'):
        try:c[k]=float(c[k]) if c.get(k) not in ('',None) else None
        except (TypeError,ValueError):c[k]=None
    c['book_id']=int(c['book_id'])
    c['completeness']=completeness(c)
    return c

def clean_author(name):
    # Only remove trailing parenthetical curriculum annotations (e.g. 'Donald Crews (red)').
    return re.sub(r'\s*\([^)]*\)\s*$','',str(name or '')).strip()

def evaluate_identity(c, book):
    if (c.get('score') or 0)<0.90:return 'review','below_0.90'
    if normalize(book['title'])!=normalize(c.get('google_title')):
        return 'review','title_not_exact'
    author=clean_author(book['author'])
    if not author or normalize(author) in ('unknown','unknown author','not available'):
        return 'review','catalog_author_missing'
    google_authors=c.get('google_authors') or []
    if not google_authors:return 'review','google_author_missing'
    sim=author_similarity(author,google_authors)
    if sim is None or sim<0.95:return 'review','author_not_verified'
    # Recomputed independently: original score may have been inflated by missing author.
    return 'eligible','exact_title_and_verified_author'

def rank(c):
    return (c['completeness'],date_key(c.get('published_date')),
            int(c['page_count']) if positive_pages(c.get('page_count')) else 0,
            str(c.get('google_volume_id') or ''))

def decide(book, candidates):
    normalized=[normalize_candidate(c) for c in candidates]
    for c in normalized:
        c['decision'],c['reason']=evaluate_identity(c,book)
    eligible=[c for c in normalized if c['decision']=='eligible']
    if eligible:
        eligible.sort(key=rank,reverse=True)
        winner=eligible[0]
        # Same exact title/author but different editions: choose richest, then newest, then pages.
        winner['decision']='auto_approved'
        for c in eligible[1:]:c['decision']='alternate_edition'
    else:winner=None
    return winner,normalized

def write_csv(path,rows):
    with path.open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,fieldnames=FIELDS,extrasaction='ignore');w.writeheader()
        for row in rows:
            w.writerow({k:json.dumps(row[k],ensure_ascii=False) if isinstance(row.get(k),(list,dict)) else row.get(k) for k in FIELDS})

def apply(db,approved,summary):
    if not approved:print('No approved matches; database unchanged.');return
    stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    backup=db.with_name(db.stem+'.pre_google_'+stamp+db.suffix)
    # SQLite online backup provides a consistent snapshot even if the DB is in WAL mode.
    src=sqlite3.connect(f'file:{urllib.parse.quote(str(db.resolve()),safe="/")}?mode=ro',uri=True)
    try:
        with sqlite3.connect(backup) as dst:src.backup(dst)
    finally:src.close()
    print('BACKUP:',backup)
    con=sqlite3.connect(db,timeout=30)
    try:
        con.execute('PRAGMA foreign_keys=ON')
        con.execute('BEGIN IMMEDIATE')
        required={'book_metadata','book_identifiers'}
        existing={r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not required.issubset(existing):raise RuntimeError('Award import metadata tables are missing')
        con.execute('''CREATE TABLE IF NOT EXISTS google_enrichment_audit (
            book_id INTEGER PRIMARY KEY REFERENCES books(id),
            google_volume_id TEXT NOT NULL, completeness INTEGER NOT NULL,
            selection_reason TEXT NOT NULL, selected_at_utc TEXT NOT NULL)''')
        changed=0;skipped=0
        for c in approved:
            bid=c['book_id']; vol=str(c['google_volume_id'] or '')
            if not vol:raise ValueError(f'Missing Google volume ID for {bid}')
            original=con.execute('SELECT title,author FROM books WHERE id=?',(bid,)).fetchone()
            if not original or original!=(c['catalog_title'],c['catalog_author']):
                raise RuntimeError(f'Catalog record changed since search: {bid}')
            prior=con.execute('SELECT provider,provider_record_id FROM book_metadata WHERE book_id=?',(bid,)).fetchone()
            if prior and prior[1]!=vol:
                skipped+=1;continue  # Never silently replace existing provider selection.
            if prior and prior[1]==vol:
                skipped+=1;continue
            con.execute('''INSERT INTO book_metadata
                (book_id,provider,provider_record_id,description,publication_date,page_count,source_payload_json,fetched_at_utc)
                VALUES (?,?,?,?,?,?,?,?)''',(
                bid,'google_books',vol,c.get('description') or None,c.get('published_date') or None,
                int(c['page_count']) if positive_pages(c.get('page_count')) else None,
                json.dumps(c,ensure_ascii=False),dt.datetime.now(dt.timezone.utc).isoformat()))
            for identifier in c.get('identifiers') or []:
                kind=str(identifier.get('type') or ''); value=str(identifier.get('identifier') or '')
                if kind in ('ISBN_10','ISBN_13') and value:
                    con.execute('''INSERT OR IGNORE INTO book_identifiers
                        (book_id,identifier_type,identifier_value,provider) VALUES (?,?,?,?)''',
                        (bid,kind,value,'google_books'))
            con.execute('''INSERT INTO google_enrichment_audit
                (book_id,google_volume_id,completeness,selection_reason,selected_at_utc)
                VALUES (?,?,?,?,?)''',(bid,vol,c['completeness'],c['reason'],dt.datetime.now(dt.timezone.utc).isoformat()))
            changed+=1
        if con.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise RuntimeError('SQLite quick_check failed')
        con.commit();print('APPLY SUCCESS:',changed,'new metadata rows;',skipped,'already enriched/skipped')
    except Exception:
        con.rollback();print('APPLY FAILED; transaction rolled back. Backup retained:',backup,file=sys.stderr);raise
    finally:con.close()

def main():
    p=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--db',type=Path,default=ROOT/'data/books.db')
    p.add_argument('--output',type=Path,default=ROOT/'data/google_books_hybrid')
    p.add_argument('--limit',type=int,default=30)
    p.add_argument('--all',action='store_true',help='Search every book in SQLite')
    p.add_argument('--apply',action='store_true',help='Write only automatically approved matches')
    p.add_argument('--pilot-csv',type=Path,help='Use previously downloaded all_candidates.csv instead of API calls')
    p.add_argument('--delay',type=float,default=0.5)
    p.add_argument('--api-key',default=os.getenv('GOOGLE_BOOKS_API_KEY',''))
    a=p.parse_args()
    if a.limit<1 or a.delay<0:p.error('Invalid limit/delay')
    if not a.db.is_file():p.error(f'Database missing: {a.db}')
    books=get_books(a.db);by_id={b['id']:b for b in books}
    grouped=defaultdict(list);errors=[]
    if a.pilot_csv:
        with a.pilot_csv.open(encoding='utf-8-sig',newline='') as f:
            for row in csv.DictReader(f):
                bid=int(row['book_id'])
                if bid not in by_id:raise ValueError(f'Pilot book ID not found in SQLite: {bid}')
                grouped[bid].append(row)
        selected=[by_id[k] for k in sorted(grouped)]
    else:
        selected=books if a.all else select_books(books,min(a.limit,len(books)),42,min(10,a.limit))
        if not a.api_key:print('WARNING: GOOGLE_BOOKS_API_KEY not set; requests may fail.',file=sys.stderr)
        for i,book in enumerate(selected,1):
            print(f'[{i}/{len(selected)}] #{book["id"]} {book["title"][:60]}',flush=True)
            try:
                response=request_google(book,a.api_key,15,2,a.delay)
                grouped[book['id']]=[make_candidate(book,v,n) for n,v in enumerate(response.get('items') or [],1) if isinstance(v,dict)]
            except Exception as exc:
                errors.append({'book_id':book['id'],'error':str(exc)})
            if i<len(selected):time.sleep(a.delay)
    approved=[];review=[];alternates=[];per_book=[]
    for book in selected:
        winner,candidates=decide(book,grouped.get(book['id'],[]))
        if winner:approved.append(winner)
        # Review only uncertain candidates with plausible titles, plus one fallback if no good results.
        uncertain=[c for c in candidates if c['decision']=='review' and (c['score'] or 0)>=0.70]
        uncertain.sort(key=lambda c:(c['score'] or 0,rank(c)),reverse=True)
        if not winner and not uncertain and candidates:
            uncertain=sorted(candidates,key=lambda c:c['score'] or 0,reverse=True)[:1]
        review.extend(uncertain[:5])
        alternates.extend(c for c in candidates if c['decision']=='alternate_edition')
        per_book.append({'book_id':book['id'],'title':book['title'],'author':book['author'],
                         'status':'auto_approved' if winner else 'needs_review' if uncertain else 'no_match',
                         'chosen_volume_id':winner['google_volume_id'] if winner else '',
                         'candidate_count':len(candidates),'review_count':len(uncertain[:5])})
    a.output.mkdir(parents=True,exist_ok=True)
    write_csv(a.output/'auto_approved.csv',approved)
    write_csv(a.output/'manual_review.csv',review)
    write_csv(a.output/'alternate_editions.csv',alternates)
    with (a.output/'book_summary.csv').open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,fieldnames=list(per_book[0]) if per_book else ['book_id']);w.writeheader();w.writerows(per_book)
    summary={'mode':'pilot_csv' if a.pilot_csv else 'all' if a.all else 'sample',
             'books_processed':len(selected),'auto_approved_books':len(approved),
             'books_needing_review':sum(r['status']=='needs_review' for r in per_book),
             'books_without_match':sum(r['status']=='no_match' for r in per_book),
             'review_candidate_rows':len(review),'alternate_editions':len(alternates),'api_errors':errors,
             'rules':'score>=0.90 AND exact normalized title AND author similarity>=0.95; rank by weighted completeness, latest publication date, page count'}
    (a.output/'summary.json').write_text(json.dumps(summary,indent=2,ensure_ascii=False),encoding='utf-8')
    print('\nHYBRID ENRICHMENT SUMMARY\n'+json.dumps(summary,indent=2,ensure_ascii=False))
    print('Outputs:',a.output.resolve())
    if a.apply:
        if errors:raise RuntimeError('API errors detected; refusing partial apply. Rerun after resolving errors.')
        apply(a.db,approved,summary)
    else:print('DRY RUN: SQLite and ChromaDB unchanged.')

if __name__=='__main__':main()
