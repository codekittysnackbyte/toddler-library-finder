#!/usr/bin/env python3
"""Incrementally synchronize SQLite books + Google enrichment into existing ChromaDB.

Default is a read-only preview. Pass --apply to write. Existing curriculum topics
are preserved from Chroma metadata/documents. No Google Books API calls are made.
"""
import argparse
import json
import re
import sqlite3
from pathlib import Path

MODEL = 'sentence-transformers/all-MiniLM-L6-v2'

def clean(value):
    return str(value).strip() if value is not None else ''

def parse_categories(raw):
    if not raw:
        return ''
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return ', '.join(map(str, data))
        if isinstance(data, str):
            return data
    except (ValueError, TypeError):
        pass
    return str(raw)

def curriculum_topics(metadata, document):
    topics = clean((metadata or {}).get('topics'))
    if topics:
        return topics
    match = re.search(r'^Curriculum topics:\s*(.*)$', document or '', re.MULTILINE)
    return match.group(1).strip() if match else ''

def document_for(book, topics):
    fields = [('Book title', book['title']), ('Author', book['author'])]
    if topics:
        fields.append(('Curriculum topics', topics))
    description = clean(book['google_description']) or clean(book['original_description'])
    if description:
        fields.append(('Description', description))
    categories = parse_categories(book['categories_json'])
    if categories:
        fields.append(('Categories', categories))
    return '\n'.join(f'{label}: {value}' for label, value in fields if clean(value))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', default='data/books.db')
    parser.add_argument('--chroma', default='data/chroma')
    parser.add_argument('--collection', default='toddler_books')
    parser.add_argument('--batch-size', type=int, default=32)
    parser.add_argument('--apply', action='store_true', help='Write updates; otherwise preview only')
    args = parser.parse_args()
    if args.batch_size < 1:
        parser.error('--batch-size must be >= 1')
    db_path = Path(args.db)
    chroma_path = Path(args.chroma)
    if not db_path.is_file():
        parser.error(f'SQLite database not found: {db_path}')
    if not (chroma_path / 'chroma.sqlite3').is_file():
        parser.error(f'Existing Chroma database not found: {chroma_path / "chroma.sqlite3"}')

    import chromadb
    from sentence_transformers import SentenceTransformer

    con = sqlite3.connect(f'file:{db_path.resolve()}?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    try:
        books = con.execute('''
            SELECT b.id, b.title, b.author, b.description AS original_description,
                   b.age_min, b.age_max,
                   g.description AS google_description, g.categories_json,
                   g.google_volume_id
            FROM books b
            LEFT JOIN google_books_enrichment g ON b.id = g.book_id
            ORDER BY b.id
        ''').fetchall()
    finally:
        con.close()

    client = chromadb.PersistentClient(path=str(chroma_path))
    collection = client.get_collection(args.collection)  # Never create a new collection silently.
    existing = collection.get(include=['documents', 'metadatas'])
    old = {str(record_id): (existing['documents'][i] or '', existing['metadatas'][i] or {})
           for i, record_id in enumerate(existing['ids'])}

    to_write = []
    unchanged = 0
    enriched = 0
    preserved_topics = 0
    for book in books:
        record_id = str(book['id'])
        old_doc, old_meta = old.get(record_id, ('', {}))
        topics = curriculum_topics(old_meta, old_doc)
        if topics:
            preserved_topics += 1
        if book['google_volume_id']:
            enriched += 1
        new_doc = document_for(book, topics)
        # Preserve all existing metadata keys, especially curriculum-specific fields.
        meta = dict(old_meta)
        meta.update({'book_id': int(book['id']), 'title': clean(book['title']),
                     'author': clean(book['author']), 'enriched': bool(book['google_volume_id'])})
        if topics:
            meta['topics'] = topics
        for key in ('age_min', 'age_max'):
            if book[key] is not None:
                meta[key] = int(book[key])
        if book['google_volume_id']:
            meta['google_volume_id'] = str(book['google_volume_id'])
        if record_id in old and old_doc == new_doc and old_meta == meta:
            unchanged += 1
            continue
        to_write.append((record_id, new_doc, meta))

    inserts = sum(1 for record_id, _, _ in to_write if record_id not in old)
    updates = len(to_write) - inserts
    print(f'SQLite books: {len(books)}; Google-enriched: {enriched}')
    print(f'Existing Chroma records: {len(old)}; existing curriculum topics retained: {preserved_topics}')
    print(f'To insert: {inserts}; to update: {updates}; unchanged: {unchanged}')
    print(f'Embedding model: {MODEL}; collection: {args.collection}; path: {chroma_path}')
    if not args.apply:
        print('PREVIEW ONLY. Add --apply to update ChromaDB.')
        return
    if not to_write:
        print('Already synchronized; nothing to update.')
        return
    model = SentenceTransformer(MODEL)
    if model.get_sentence_embedding_dimension() != 384:
        raise RuntimeError('Unexpected embedding dimensions; refusing to modify existing collection')
    for start in range(0, len(to_write), args.batch_size):
        batch = to_write[start:start + args.batch_size]
        ids, docs, metas = zip(*batch)
        vectors = model.encode(list(docs), normalize_embeddings=True, show_progress_bar=False).tolist()
        collection.upsert(ids=list(ids), documents=list(docs), metadatas=list(metas), embeddings=vectors)
        print(f'Upserted {min(start + len(batch), len(to_write))}/{len(to_write)}')
    print(f'Done. Chroma collection now contains {collection.count()} records.')

if __name__ == '__main__':
    main()
