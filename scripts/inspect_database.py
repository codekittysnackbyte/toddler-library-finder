#!/usr/bin/env python3
"""Read-only SQLite schema inspection for Toddler Library Finder.

Usage:
    python scripts/inspect_database.py
    python scripts/inspect_database.py --db data/books.db --samples 3

Creates a JSON report next to the database by default. Never writes to SQLite.
"""
from __future__ import annotations
import argparse
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def safe_value(value):
    if isinstance(value, bytes):
        return f'<BLOB {len(value)} bytes>'
    return value


def inspect(db: Path, sample_count: int) -> dict:
    if not db.is_file():
        raise FileNotFoundError(f'Database not found: {db}')
    # URI mode=ro prevents accidental writes and prevents creation of missing DBs.
    uri = db.resolve().as_uri() + '?mode=ro'
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute('PRAGMA query_only = ON')
        version = connection.execute('SELECT sqlite_version()').fetchone()[0]
        integrity = connection.execute('PRAGMA quick_check').fetchone()[0]
        objects = connection.execute('''
            SELECT name, type, sql FROM sqlite_master
            WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%'
            ORDER BY type, name
        ''').fetchall()
        report = {
            'database': str(db.resolve()),
            'inspected_at_utc': datetime.now(timezone.utc).isoformat(),
            'sqlite_version': version,
            'quick_check': integrity,
            'objects': [],
        }
        for obj in objects:
            name, kind = obj['name'], obj['type']
            info = {
                'name': name, 'type': kind, 'create_sql': obj['sql'],
                'columns': [dict(r) for r in connection.execute(f'PRAGMA table_info({quoted(name)})')],
                'foreign_keys': [dict(r) for r in connection.execute(f'PRAGMA foreign_key_list({quoted(name)})')],
                'indexes': [], 'row_count': None, 'sample_rows': [],
            }
            if kind == 'table':
                info['indexes'] = [dict(r) for r in connection.execute(f'PRAGMA index_list({quoted(name)})')]
            try:
                info['row_count'] = connection.execute(f'SELECT COUNT(*) FROM {quoted(name)}').fetchone()[0]
                if sample_count:
                    sample = connection.execute(f'SELECT * FROM {quoted(name)} LIMIT ?', (sample_count,))
                    info['sample_rows'] = [
                        {k: safe_value(v) for k, v in dict(row).items()} for row in sample
                    ]
            except sqlite3.DatabaseError as exc:
                info['read_error'] = str(exc)
            report['objects'].append(info)
        return report
    finally:
        connection.close()


def main():
    project_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=project_root / 'data' / 'books.db')
    parser.add_argument('--samples', type=int, default=3)
    parser.add_argument('--output', type=Path, default=None)
    args = parser.parse_args()
    if not 0 <= args.samples <= 20:
        parser.error('--samples must be between 0 and 20')
    report = inspect(args.db, args.samples)
    print('SQLITE DATABASE INSPECTION (READ ONLY)')
    print('Database:', report['database'])
    print('Quick check:', report['quick_check'])
    for obj in report['objects']:
        print(f"\n{obj['type'].upper()}: {obj['name']} ({obj['row_count']} rows)")
        print('Columns:')
        for col in obj['columns']:
            print(f"  {col['name']}: {col['type'] or '(untyped)'}" +
                  (' [PRIMARY KEY]' if col['pk'] else '') +
                  (' [NOT NULL]' if col['notnull'] else ''))
        if obj['foreign_keys']:
            print('Foreign keys:', json.dumps(obj['foreign_keys'], ensure_ascii=False))
        if obj['indexes']:
            print('Indexes:', ', '.join(i['name'] for i in obj['indexes']))
        if obj['sample_rows']:
            print('Sample rows:')
            for row in obj['sample_rows']:
                print(' ', json.dumps(row, ensure_ascii=False, default=str))
    output = args.output or project_root / 'data' / 'database_inspection.json'
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding='utf-8')
    print('\nJSON report:', output)
    print('SQLite database was not modified.')


if __name__ == '__main__':
    main()
