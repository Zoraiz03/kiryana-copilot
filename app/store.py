"""Single SQLite transaction for each state transition; money is decimal strings."""
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
DB = Path(os.getenv('KIRYANA_DB', str(ROOT / 'runtime/shop.sqlite3')))

def now():
    return datetime.now(ZoneInfo('Asia/Karachi')).isoformat(timespec='seconds')

def initial_state():
    catalog = json.loads((ROOT / 'data/catalog.json').read_text())
    customers = json.loads((ROOT / 'data/customers.json').read_text())
    return {'catalog': {p['sku']:p for p in catalog}, 'customers': {c['phone']:c for c in customers},
            'orders': {}, 'messages': [], 'decisions': [], 'traces': [], 'ledger': [], 'corrections': {}, 'sequence': 0}

def connect():
    DB.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB, timeout=60)
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('CREATE TABLE IF NOT EXISTS shop (id INTEGER PRIMARY KEY CHECK(id=1), state TEXT NOT NULL)')
    db.execute('INSERT OR IGNORE INTO shop VALUES (1, ?)', (json.dumps(initial_state()),))
    db.commit()
    return db

@contextmanager
def transaction():
    db = connect()
    try:
        db.execute('BEGIN IMMEDIATE')
        state = json.loads(db.execute('SELECT state FROM shop WHERE id=1').fetchone()[0])
        yield state
        db.execute('UPDATE shop SET state=? WHERE id=1', (json.dumps(state, ensure_ascii=False),))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()

def snapshot():
    db = connect()
    try:
        return json.loads(db.execute('SELECT state FROM shop WHERE id=1').fetchone()[0])
    finally:
        db.close()
