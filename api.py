import logging
import os
import sqlite3
from collections.abc import Iterator
from contextlib import asynccontextmanager, closing
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

import db
from schemas import (
    AIDraftOutput,
    DashboardResult,
    DecisionRequest,
    DecisionResult,
    DraftSource,
    ImportRequest,
    ImportResult,
    InvoiceDetail,
    StoredDraft,
)

logger = logging.getLogger(__name__)


def get_connection(request: Request) -> Iterator[sqlite3.Connection]:
    with closing(db.connect(request.app.state.db_path, check_same_thread=False)) as connection:
        yield connection


Connection = Annotated[sqlite3.Connection, Depends(get_connection)]


def _template_draft(detail: dict) -> AIDraftOutput:
    invoice = detail["invoice"] or {}
    invoice_no = invoice.get("invoice_no", detail["doc_id"])
    lines = []

    for finding in detail["findings"]:
        values = []
        if finding["billed_value"] is not None:
            values.append(f'billed {finding["billed_value"]}')
        if finding["expected_value"] is not None:
            values.append(f'expected {finding["expected_value"]}')
        label = finding["check_type"].replace("_", " ").capitalize()
        evidence = "; ".join(
            f'{item["source_file"]} ({item["locator"]})' for item in finding["evidence"]
        )
        comparison = f' ({", ".join(values)})' if values else ""
        lines.append(f"{label}{comparison}. Evidence: {evidence}.")

    if not detail["invoice"] or not detail["matched_record"]:
        lines.append("The invoice fields or matching PO and shipment record are incomplete.")

    summary = "\n".join(lines) or "All supplied invoice checks passed."
    if detail["recommendation"] == "APPROVE":
        return AIDraftOutput(plain_english_summary=summary)

    return AIDraftOutput(
        plain_english_summary=summary,
        dispute_subject=f"Invoice {invoice_no} — request for clarification",
        dispute_body=(
            f"Hello,\n\nPlease review these findings for invoice {invoice_no}:\n\n"
            f"{summary}\n\nPlease share a corrected invoice or the relevant supporting records."
        ),
    )


def _generate_draft(detail: dict) -> tuple[AIDraftOutput, DraftSource]:
    try:
        from analyzer import generate_draft

        invoice = detail["invoice"] or {}
        draft = generate_draft(
            invoice_no=invoice.get("invoice_no", detail["doc_id"]),
            findings=detail["findings"],
            recommendation=detail["recommendation"],
        )
        return AIDraftOutput.model_validate(draft), "GEMINI"
    except Exception as error:
        logger.info("Using template draft after %s", type(error).__name__)
        return _template_draft(detail), "TEMPLATE"


def create_app(db_path: str | Path | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db.init_db(app.state.db_path)
        yield

    app = FastAPI(title="Invoice & SLA Dispute Resolver", lifespan=lifespan)
    configured_path = db_path or os.environ.get("INVOICE_DB_PATH")
    app.state.db_path = Path(configured_path) if configured_path else db.DEFAULT_DB_PATH

    @app.exception_handler(db.InvoiceNotFound)
    async def invoice_not_found(_request: Request, error: db.InvoiceNotFound):
        return JSONResponse(status_code=404, content={"detail": str(error)})

    @app.exception_handler(db.WorkflowConflict)
    async def workflow_conflict(_request: Request, error: db.WorkflowConflict):
        return JSONResponse(status_code=409, content={"detail": str(error)})

    @app.get("/health")
    def health(connection: Connection) -> dict[str, str]:
        connection.execute("SELECT doc_id FROM invoices LIMIT 1")
        return {"status": "ok"}

    @app.post("/ingest", response_model=ImportResult)
    def ingest(connection: Connection, payload: ImportRequest | None = None):
        if payload is None:
            source = os.environ.get("INVOICE_DATA_JSON")
            if not source:
                raise HTTPException(400, "Provide an import payload or set INVOICE_DATA_JSON")
            try:
                payload = ImportRequest.model_validate_json(Path(source).read_bytes())
            except OSError as error:
                raise HTTPException(
                    503, "Could not read the configured import file"
                ) from error
            except ValidationError as error:
                raise HTTPException(
                    422, "The configured import file has an invalid invoice payload"
                ) from error

        try:
            return db.import_invoices(connection, payload.invoices)
        except ValueError as error:
            raise HTTPException(
                422, "The import contains a value that cannot be stored as JSON"
            ) from error

    @app.get("/dashboard", response_model=DashboardResult)
    def dashboard(connection: Connection):
        with connection:
            connection.execute("BEGIN")
            return db.dashboard(connection)

    @app.get("/invoices/{doc_id}", response_model=InvoiceDetail)
    def get_invoice(doc_id: str, connection: Connection):
        with connection:
            connection.execute("BEGIN")
            return db.invoice_detail(connection, doc_id)

    @app.post("/invoices/{doc_id}/analyze", response_model=StoredDraft)
    def analyze(doc_id: str, connection: Connection):
        with connection:
            connection.execute("BEGIN")
            detail = db.invoice_detail(connection, doc_id)
        draft, source = _generate_draft(detail)
        return db.save_draft(connection, doc_id, draft, source)

    @app.post("/invoices/{doc_id}/decision", response_model=DecisionResult)
    def decide(doc_id: str, payload: DecisionRequest, connection: Connection):
        return db.record_decision(connection, doc_id, payload)

    return app


app = create_app()
