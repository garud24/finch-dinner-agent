"""Shared local store. All importers and rules read/write finch.db."""
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent / "finch.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts (
    person_id      TEXT PRIMARY KEY,   -- lowest CRM id for this person
    source_ids     TEXT NOT NULL,      -- JSON list of every CRM id merged in
    name           TEXT,
    company        TEXT,
    title          TEXT,
    account_stage  TEXT,
    email          TEXT,               -- lowercased, NULL if missing
    do_not_contact INTEGER NOT NULL,
    is_competitor  INTEGER NOT NULL,
    notes          TEXT                -- JSON list of data-quality notes
);
CREATE TABLE IF NOT EXISTS ingest_runs (
    source      TEXT PRIMARY KEY,
    rows_read   INTEGER,
    unique_ids  INTEGER,
    people      INTEGER,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS venues (
    venue_id             TEXT PRIMARY KEY,
    name                 TEXT,
    neighborhood         TEXT,
    source_urls          TEXT NOT NULL,   -- JSON list, >1 if duplicate listings merged
    status               TEXT NOT NULL,   -- open | closed | unknown
    status_evidence      TEXT,
    capacity             INTEGER,         -- guaranteed private-room seats, NULL if unknown
    capacity_conditional INTEGER,         -- bigger number that depends on something
    capacity_evidence    TEXT,
    price_low            INTEGER,
    price_high           INTEGER,
    price_evidence       TEXT,
    noise                TEXT,            -- quiet | loud | unknown
    noise_evidence       TEXT,
    notes                TEXT,            -- JSON list of data-quality notes
    raw_text             TEXT
);
"""

def connect(path=DB_PATH):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn