from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from schemas import (
        AIDraftOutput,
        DecisionRequest,
        DraftSource,
        ImportRecord,
        Recommendation,
    )


DEFAULT_DB_PATH = Path(__file__).with_name("invoices.db")

DECISION_STATUSES = {
    "APPROVE": "APPROVED",
    "DISPUTE": "DISPUTED",
    "SEND_TO_REVIEW": "IN_REVIEW",
}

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


def connect(
    db_path: str | Path = DEFAULT_DB_PATH, *, check_same_thread: bool = True
) -> sqlite3.Connection:
    connection = sqlite3.connect(db_path, check_same_thread=check_same_thread)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA recursive_triggers = ON")
    return connection


def init_db(db_path: str | Path = DEFAULT_DB_PATH) -> None:
    with closing(connect(db_path)) as connection:
        connection.executescript(SCHEMA)


class InvoiceNotFound(Exception):
    pass


class WorkflowConflict(Exception):
    pass


def _dump_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _to_paise(amount: Decimal | None) -> int | None:
    if amount is None:
        return None
    return int((amount * 100).to_integral_value(rounding=ROUND_HALF_UP))


def _format_inr(paise: int | None) -> str | None:
    if paise is None:
        return None
    return f"{Decimal(paise).scaleb(-2):.2f}"


def _recommend(record: ImportRecord) -> Recommendation:
    severities = {finding.severity for finding in record.findings}
    if record.invoice is None or not record.matched_record or "HUMAN_REVIEW" in severities:
        return "HUMAN_REVIEW"
    if "DISPUTE" in severities:
        return "DISPUTE"
    return "APPROVE"


def import_invoices(connection: sqlite3.Connection, records: list[ImportRecord]) -> dict:
    imported = 0
    unchanged = 0

    with connection:
        connection.execute("BEGIN IMMEDIATE")
        for record in records:
            payload = record.model_dump(mode="json")
            fingerprint = sha256(_dump_json(payload).encode("utf-8")).hexdigest()
            existing = connection.execute(
                "SELECT input_fingerprint FROM invoices WHERE doc_id = ?", (record.doc_id,)
            ).fetchone()

            if existing:
                if existing["input_fingerprint"] != fingerprint:
                    raise WorkflowConflict(f"Import would replace existing document {record.doc_id}")
                unchanged += 1
                continue

            fields = payload["invoice"] or {}
            total = record.invoice.invoice_total_inr if record.invoice is not None else None
            matched_record = payload["matched_record"]
            connection.execute(
                """
                INSERT INTO invoices (
                    doc_id, vendor, invoice_no, invoice_date, po_no, shipment_id,
                    billed_total_paise, input_fingerprint, invoice_json,
                    matched_record_json, recommendation
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.doc_id,
                    fields.get("vendor"),
                    fields.get("invoice_no"),
                    fields.get("invoice_date"),
                    fields.get("po_no"),
                    fields.get("shipment_id"),
                    _to_paise(total),
                    fingerprint,
                    _dump_json(fields) if fields else None,
                    _dump_json(matched_record) if matched_record is not None else None,
                    _recommend(record),
                ),
            )
            connection.executemany(
                """
                INSERT INTO findings (
                    doc_id, check_type, severity, billed_value, expected_value,
                    difference_paise, amount_kind, evidence_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        record.doc_id,
                        finding.check_type,
                        finding.severity,
                        finding.billed_value,
                        finding.expected_value,
                        _to_paise(finding.difference_inr),
                        finding.amount_kind,
                        _dump_json(serialized["evidence"]),
                    )
                    for finding, serialized in zip(record.findings, payload["findings"], strict=True)
                ],
            )
            connection.execute(
                """
                INSERT INTO audit_log (doc_id, event_type, actor, status_after)
                VALUES (?, 'IMPORT', 'system', 'PENDING')
                """,
                (record.doc_id,),
            )
            imported += 1

    return {"imported": imported, "unchanged": unchanged}


def dashboard(connection: sqlite3.Connection) -> dict:
    rows = connection.execute(
        """
        SELECT doc_id, vendor, invoice_no, billed_total_paise, recommendation, status, updated_at
        FROM invoices
        ORDER BY doc_id
        """
    ).fetchall()
    status_counts = dict.fromkeys(("PENDING", *DECISION_STATUSES.values()), 0)
    unique_invoices = set()
    queue = []
    for row in rows:
        invoice = dict(row)
        invoice["billed_total_inr"] = _format_inr(invoice.pop("billed_total_paise"))
        vendor = (row["vendor"] or "").strip().casefold()
        number = (row["invoice_no"] or "").strip().casefold()
        if vendor and number:
            unique_invoices.add((vendor, number))
        status_counts[row["status"]] += 1
        queue.append(invoice)

    # Multiple findings can describe the same charge.
    amounts = connection.execute(
        """
        SELECT amount_kind, SUM(difference_paise) AS paise
        FROM findings AS finding
        WHERE severity = 'DISPUTE' AND difference_paise > 0
          AND amount_kind IN ('OVERCHARGE', 'SLA_CREDIT', 'DUPLICATE_EXPOSURE')
          AND (amount_kind = 'DUPLICATE_EXPOSURE' OR NOT EXISTS (
              SELECT 1 FROM findings AS duplicate
              WHERE duplicate.doc_id = finding.doc_id
                AND duplicate.severity = 'DISPUTE'
                AND duplicate.amount_kind = 'DUPLICATE_EXPOSURE'
          ))
        GROUP BY doc_id, amount_kind
        HAVING COUNT(*) = 1
        """
    )
    confirmed_paise = 0
    duplicate_paise = 0
    for amount in amounts:
        if amount["amount_kind"] == "DUPLICATE_EXPOSURE":
            duplicate_paise += amount["paise"]
        else:
            confirmed_paise += amount["paise"]

    return {
        "document_count": len(queue),
        "unique_invoice_count": len(unique_invoices),
        "status_counts": status_counts,
        "confirmed_at_risk_inr": _format_inr(confirmed_paise),
        "duplicate_exposure_inr": _format_inr(duplicate_paise),
        "invoices": queue,
    }


def _invoice_row(connection: sqlite3.Connection, doc_id: str) -> sqlite3.Row:
    row = connection.execute("SELECT * FROM invoices WHERE doc_id = ?", (doc_id,)).fetchone()
    if row is None:
        raise InvoiceNotFound(f"Invoice document {doc_id} does not exist")
    return row


def invoice_detail(connection: sqlite3.Connection, doc_id: str) -> dict:
    row = _invoice_row(connection, doc_id)
    findings = []
    for stored in connection.execute(
        "SELECT * FROM findings WHERE doc_id = ? ORDER BY id", (doc_id,)
    ):
        finding = dict(stored)
        finding["difference_inr"] = _format_inr(finding.pop("difference_paise"))
        finding["evidence"] = json.loads(finding.pop("evidence_json"))
        findings.append(finding)

    history = []
    for stored in connection.execute(
        "SELECT * FROM audit_log WHERE doc_id = ? ORDER BY id", (doc_id,)
    ):
        event = dict(stored)
        event["details"] = json.loads(event.pop("details_json"))
        history.append(event)

    draft = connection.execute(
        "SELECT * FROM ai_drafts WHERE doc_id = ?", (doc_id,)
    ).fetchone()
    return {
        "doc_id": doc_id,
        "invoice": json.loads(row["invoice_json"]) if row["invoice_json"] else None,
        "matched_record": (
            json.loads(row["matched_record_json"]) if row["matched_record_json"] else None
        ),
        "recommendation": row["recommendation"],
        "status": row["status"],
        "updated_at": row["updated_at"],
        "findings": findings,
        "draft": dict(draft) if draft is not None else None,
        "audit_log": history,
    }


def save_draft(
    connection: sqlite3.Connection, doc_id: str, draft: AIDraftOutput, source: DraftSource
) -> dict:
    payload = draft.model_dump()
    with connection:
        connection.execute(
            """
            INSERT INTO ai_drafts (doc_id, plain_english_summary, dispute_subject, dispute_body, source)
            VALUES (:doc_id, :plain_english_summary, :dispute_subject, :dispute_body, :source)
            ON CONFLICT (doc_id) DO UPDATE SET
                plain_english_summary = excluded.plain_english_summary,
                dispute_subject = excluded.dispute_subject,
                dispute_body = excluded.dispute_body,
                source = excluded.source,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            """,
            {"doc_id": doc_id, "source": source, **payload},
        )
        row = connection.execute("SELECT * FROM ai_drafts WHERE doc_id = ?", (doc_id,)).fetchone()
    return dict(row)


def record_decision(
    connection: sqlite3.Connection, doc_id: str, decision: DecisionRequest
) -> dict:
    next_status = DECISION_STATUSES[decision.action]
    edited = {}
    if decision.action == "DISPUTE":
        edited = decision.model_dump(
            include={"dispute_subject", "dispute_body"}, exclude_unset=True
        )

    with connection:
        connection.execute("BEGIN IMMEDIATE")
        row = _invoice_row(connection, doc_id)
        if decision.action == "APPROVE" and row["recommendation"] != "APPROVE":
            raise WorkflowConflict("Resolve the flagged findings before approval")

        previous = connection.execute(
            """
            SELECT id, comment, details_json FROM audit_log
            WHERE doc_id = ? AND event_type = 'DECISION'
            ORDER BY id DESC LIMIT 1
            """,
            (doc_id,),
        ).fetchone()

        if previous is not None and row["status"] == next_status:
            previous_details = json.loads(previous["details_json"])
            if (
                previous_details.get("action") == decision.action
                and previous["comment"] == decision.comment
                and all(previous_details.get(key) == value for key, value in edited.items())
            ):
                return {"doc_id": doc_id, "status": next_status, "audit_event_id": previous["id"]}

        details = {"action": decision.action}
        if decision.action == "DISPUTE":
            draft = connection.execute(
                "SELECT dispute_subject, dispute_body FROM ai_drafts WHERE doc_id = ?", (doc_id,)
            ).fetchone()
            if draft is not None:
                details.update(dict(draft))
            details.update(edited)

        connection.execute(
            """
            UPDATE invoices
            SET status = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE doc_id = ?
            """,
            (next_status, doc_id),
        )
        event = connection.execute(
            """
            INSERT INTO audit_log (
                doc_id, event_type, actor, status_before, status_after, comment, details_json
            ) VALUES (?, 'DECISION', 'demo_reviewer', ?, ?, ?, ?)
            """,
            (doc_id, row["status"], next_status, decision.comment, _dump_json(details)),
        )
        return {"doc_id": doc_id, "status": next_status, "audit_event_id": event.lastrowid}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Initialize the invoice review database.")
    parser.add_argument("db_path", nargs="?", type=Path, default=DEFAULT_DB_PATH)
    args = parser.parse_args()
    init_db(args.db_path)
    print(f"Initialized {args.db_path.resolve()}")
