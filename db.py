"""SQLite schema and connections for the invoice review workflow."""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path


DEFAULT_DB_PATH = Path(__file__).with_name("invoices.db")

SCHEMA = """
BEGIN;

CREATE TABLE IF NOT EXISTS invoices (
    doc_id TEXT NOT NULL PRIMARY KEY,
    vendor TEXT,
    invoice_no TEXT,
    invoice_date TEXT,
    po_no TEXT,
    shipment_id TEXT,
    billed_total_paise INTEGER,
    input_fingerprint TEXT NOT NULL,
    invoice_json TEXT CHECK (
        invoice_json IS NULL OR json_type(invoice_json) = 'object'
    ),
    matched_record_json TEXT CHECK (
        matched_record_json IS NULL OR json_type(matched_record_json) = 'object'
    ),
    recommendation TEXT NOT NULL CHECK (
        recommendation IN ('APPROVE', 'DISPUTE', 'HUMAN_REVIEW')
    ),
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (
        status IN ('PENDING', 'APPROVED', 'DISPUTED', 'IN_REVIEW')
    ),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    CHECK (status <> 'APPROVED' OR recommendation = 'APPROVE')
) STRICT;

-- Duplicate submissions share an invoice number but keep separate doc IDs.
CREATE INDEX IF NOT EXISTS invoices_vendor_number_idx
    ON invoices (vendor, invoice_no);

CREATE TABLE IF NOT EXISTS findings (
    id INTEGER PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES invoices (doc_id) ON DELETE RESTRICT,
    check_type TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('DISPUTE', 'HUMAN_REVIEW')),
    billed_value TEXT,
    expected_value TEXT,
    difference_paise INTEGER,
    amount_kind TEXT CHECK (
        amount_kind IN ('OVERCHARGE', 'SLA_CREDIT', 'DUPLICATE_EXPOSURE', 'TAX_VARIANCE')
    ),
    evidence_json TEXT NOT NULL CHECK (json_type(evidence_json) = 'array')
) STRICT;

CREATE INDEX IF NOT EXISTS findings_doc_idx ON findings (doc_id);

CREATE TABLE IF NOT EXISTS ai_drafts (
    doc_id TEXT NOT NULL PRIMARY KEY
        REFERENCES invoices (doc_id) ON DELETE RESTRICT,
    plain_english_summary TEXT NOT NULL,
    dispute_subject TEXT,
    dispute_body TEXT,
    source TEXT NOT NULL CHECK (source IN ('GEMINI', 'TEMPLATE')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

-- Decision details can store the exact subject/body submitted by the reviewer.
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES invoices (doc_id) ON DELETE RESTRICT,
    event_type TEXT NOT NULL,
    occurred_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    actor TEXT NOT NULL,
    status_before TEXT CHECK (
        status_before IN ('PENDING', 'APPROVED', 'DISPUTED', 'IN_REVIEW')
    ),
    status_after TEXT CHECK (
        status_after IN ('PENDING', 'APPROVED', 'DISPUTED', 'IN_REVIEW')
    ),
    comment TEXT,
    details_json TEXT NOT NULL DEFAULT '{}' CHECK (json_type(details_json) = 'object')
) STRICT;

CREATE INDEX IF NOT EXISTS audit_log_doc_idx ON audit_log (doc_id);

CREATE TRIGGER IF NOT EXISTS audit_log_reject_update
    BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;

CREATE TRIGGER IF NOT EXISTS audit_log_reject_delete
    BEFORE DELETE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;

COMMIT;
"""


def connect(db_path: str | Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """Open a connection with row names and foreign key checks enabled."""
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA recursive_triggers = ON")
    return connection


def init_db(db_path: str | Path = DEFAULT_DB_PATH) -> None:
    """Create the schema while preserving existing rows."""
    with closing(connect(db_path)) as connection:
        connection.executescript(SCHEMA)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Initialize the invoice review database.")
    parser.add_argument("db_path", nargs="?", type=Path, default=DEFAULT_DB_PATH)
    args = parser.parse_args()
    init_db(args.db_path)
    print(f"Initialized {args.db_path.resolve()}")
