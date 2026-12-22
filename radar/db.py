"""SQLite-Speicher. Die Datei liegt in data/radar.db und wird vom Workflow eingecheckt."""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS seen (
    source TEXT NOT NULL,          -- form4 | house | senate
    key    TEXT NOT NULL,          -- Accession-Nr. bzw. DocID / Report-ID
    seen_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (source, key)
);

-- Alle Insider-Transaktionen (auch Routine), Basis für Routine- und Cluster-Erkennung
CREATE TABLE IF NOT EXISTS insider_tx (
    accession TEXT NOT NULL,
    line INTEGER NOT NULL,
    issuer_cik TEXT, issuer_name TEXT, ticker TEXT,
    owner_cik TEXT, owner_name TEXT, owner_title TEXT,
    is_director INTEGER, is_officer INTEGER, is_ten_pct INTEGER,
    tx_date TEXT, filed_date TEXT, code TEXT, acq_disp TEXT,
    shares REAL, price REAL, value REAL, shares_after REAL,
    direct TEXT, plan_10b5_1 INTEGER,
    url TEXT,
    PRIMARY KEY (accession, line)
);
CREATE INDEX IF NOT EXISTS ix_itx_owner ON insider_tx(owner_cik, tx_date);
CREATE INDEX IF NOT EXISTS ix_itx_issuer ON insider_tx(issuer_cik, tx_date);

-- Kompakte Handelshistorie je Insider (Monate mit Börsenkauf/-verkauf, Code P oder S).
-- Grundlage für die Routine-Erkennung nach Cohen/Malloy/Pomorski (2012).
CREATE TABLE IF NOT EXISTS insider_activity (
    owner_cik TEXT NOT NULL,
    ym TEXT NOT NULL,              -- 'YYYY-MM'
    PRIMARY KEY (owner_cik, ym)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS congress_tx (
    chamber TEXT NOT NULL,         -- house | senate
    report_id TEXT NOT NULL,
    line INTEGER NOT NULL,
    member TEXT, bioguide TEXT, state TEXT, party TEXT,
    owner TEXT, ticker TEXT, asset TEXT, tx_type TEXT,   -- purchase | sale | exchange
    tx_date TEXT, filed_date TEXT,
    amount_low REAL, amount_high REAL,
    url TEXT,
    PRIMARY KEY (chamber, report_id, line)
);
CREATE INDEX IF NOT EXISTS ix_ctx_ticker ON congress_tx(ticker, tx_date);

CREATE TABLE IF NOT EXISTS signals (
    id TEXT PRIMARY KEY,           -- z. B. form4:ACCESSION oder house:DOCID:TICKER
    kind TEXT NOT NULL,            -- insider | congress
    ticker TEXT, name TEXT,
    created_at TEXT NOT NULL,
    score INTEGER NOT NULL,
    reasons TEXT NOT NULL,         -- JSON-Liste
    summary TEXT NOT NULL,
    size_usd REAL, insider_price REAL,
    url TEXT,
    pushed INTEGER NOT NULL DEFAULT 0,
    digested INTEGER NOT NULL DEFAULT 0
);

-- Paper-Trading: Einstiegskurs zum Zeitpunkt des Signals, spätere Bewertungen
CREATE TABLE IF NOT EXISTS paper (
    signal_id TEXT PRIMARY KEY REFERENCES signals(id),
    ticker TEXT NOT NULL,
    entry_date TEXT, entry_price REAL,
    bench_entry REAL,
    status TEXT NOT NULL DEFAULT 'pending'  -- pending | open | no_price
);
CREATE TABLE IF NOT EXISTS paper_marks (
    signal_id TEXT NOT NULL,
    horizon INTEGER NOT NULL,      -- Handelstage
    mark_date TEXT, price REAL, bench_price REAL,
    ret REAL, bench_ret REAL, excess REAL,
    PRIMARY KEY (signal_id, horizon)
);

CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


def _migrate(con: sqlite3.Connection) -> None:
    """Ergänzt Spalten in bestehenden Datenbanken."""
    for table, col, decl in (("insider_tx", "security", "TEXT"), ("insider_tx", "owner_ciks", "TEXT"),
                             ("signals", "late", "INTEGER NOT NULL DEFAULT 0")):
        if col not in {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(SCHEMA)
    _migrate(con)
    return con


def mark_seen(con: sqlite3.Connection, source: str, key: str) -> None:
    con.execute("INSERT OR IGNORE INTO seen(source, key) VALUES (?, ?)", (source, key))


def is_seen(con: sqlite3.Connection, source: str, key: str) -> bool:
    return con.execute("SELECT 1 FROM seen WHERE source=? AND key=?", (source, key)).fetchone() is not None


def kv_get(con, k, default=None):
    row = con.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return row["v"] if row else default


def kv_set(con, k, v):
    con.execute("INSERT INTO kv(k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))
