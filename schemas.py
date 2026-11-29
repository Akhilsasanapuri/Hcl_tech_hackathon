from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, JsonValue, model_validator

DocumentId = Annotated[str, Field(min_length=1, max_length=255, pattern=r"^[^/\\]+$")]
Money = Annotated[Decimal, Field(max_digits=16)]
Recommendation = Literal["APPROVE", "DISPUTE", "HUMAN_REVIEW"]
Severity = Literal["DISPUTE", "HUMAN_REVIEW"]
AmountKind = Literal["OVERCHARGE", "SLA_CREDIT", "DUPLICATE_EXPOSURE", "TAX_VARIANCE"]
ReviewAction = Literal["APPROVE", "DISPUTE", "SEND_TO_REVIEW"]
WorkflowStatus = Literal["PENDING", "APPROVED", "DISPUTED", "IN_REVIEW"]
DraftSource = Literal["GEMINI", "TEMPLATE"]


class ExtractedInvoice(BaseModel):
    doc_id: DocumentId
    invoice_no: str
    invoice_date: str
    vendor: str
    po_no: str
    shipment_id: str
    quantity: Decimal
    unit_rate_inr: Money
    line_haul_inr: Money
    fuel_surcharge_inr: Money
    other_charge_inr: Money = Decimal("0.00")
    subtotal_inr: Money
    gst_inr: Money
    invoice_total_inr: Money
    intake_note: str | None = None
    vendor_note: str | None = None


class Evidence(BaseModel):
    source_file: str
    locator: str
    excerpt: str


class Finding(BaseModel):
    check_type: str
    severity: Severity
    billed_value: str | None = None
    expected_value: str | None = None
    difference_inr: Money | None = None
    amount_kind: AmountKind | None = None
    evidence: list[Evidence] = Field(min_length=1)


class ImportRecord(BaseModel):
    doc_id: DocumentId
    invoice: ExtractedInvoice | None
    matched_record: dict[str, JsonValue] | None
    findings: list[Finding]

    @model_validator(mode="after")
    def validate_document(self) -> Self:
        if self.invoice is not None and self.invoice.doc_id != self.doc_id:
            raise ValueError("Invoice doc_id must match the import record")
        return self


class ImportRequest(BaseModel):
    invoices: list[ImportRecord] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_unique_documents(self) -> Self:
        doc_ids = {record.doc_id for record in self.invoices}
        if len(doc_ids) != len(self.invoices):
            raise ValueError("Use each doc_id only once per import")
        return self


class AIDraftOutput(BaseModel):
    plain_english_summary: str = Field(min_length=1)
    dispute_subject: str | None = None
    dispute_body: str | None = None


class DecisionRequest(BaseModel):
    action: ReviewAction
    comment: str | None = None
    dispute_subject: str | None = None
    dispute_body: str | None = None


class ImportResult(BaseModel):
    imported: int
    unchanged: int


class QueueEntry(BaseModel):
    doc_id: str
    vendor: str | None
    invoice_no: str | None
    billed_total_inr: str | None
    recommendation: Recommendation
    status: WorkflowStatus
    updated_at: str


class DashboardResult(BaseModel):
    document_count: int
    unique_invoice_count: int
    status_counts: dict[WorkflowStatus, int]
    confirmed_at_risk_inr: str
    duplicate_exposure_inr: str
    invoices: list[QueueEntry]


class StoredFinding(Finding):
    id: int
    doc_id: str


class StoredDraft(AIDraftOutput):
    doc_id: str
    source: DraftSource
    updated_at: str


class AuditEvent(BaseModel):
    id: int
    doc_id: str
    event_type: str
    occurred_at: str
    actor: str
    status_before: WorkflowStatus | None
    status_after: WorkflowStatus | None
    comment: str | None
    details: dict[str, JsonValue]


class InvoiceDetail(BaseModel):
    doc_id: str
    invoice: dict[str, JsonValue] | None
    matched_record: dict[str, JsonValue] | None
    recommendation: Recommendation
    status: WorkflowStatus
    updated_at: str
    findings: list[StoredFinding]
    draft: StoredDraft | None
    audit_log: list[AuditEvent]


class DecisionResult(BaseModel):
    doc_id: str
    status: WorkflowStatus
    audit_event_id: int
