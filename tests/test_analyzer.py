"""Task 3 tests: no API, no Gemini, no other team files needed."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.pop("GOOGLE_API_KEY", None)
import analyzer  # noqa: E402

FUEL = {"check_type": "FUEL_SURCHARGE_CAP", "severity": "DISPUTE", "billed_value": "3000.00 INR",
        "expected_value": "2400.00 INR", "difference_inr": "600.00", "amount_kind": "OVERCHARGE",
        "evidence": [{"source_file": "Shared_Contract_Rules.pdf", "locator": "Page 1, Fuel",
                      "excerpt": "Fuel surcharge is capped at 8% of line-haul value."}]}
POD = {"check_type": "MISSING_POD", "severity": "HUMAN_REVIEW", "billed_value": "15292.80 INR",
       "expected_value": None, "difference_inr": "15292.80", "amount_kind": None,
       "evidence": [{"source_file": "Vendor_PO_Shipment_Data.xlsx", "locator": "Case Data, row 11",
                     "excerpt": "receiver_delivery_time=Not recorded"}]}


def test_indian_rupee_format():
    assert analyzer.inr("1234567.5") == "₹12,34,567.50"
    assert analyzer.inr("3000.00 INR") == "₹3,000"
    assert analyzer.inr("-106.00") == "-₹106"


def test_dispute_draft():
    draft = analyzer.generate_draft(invoice_no="DF-220", findings=[FUEL], recommendation="DISPUTE",
                                    invoice={"vendor": "Delta Freight"})
    assert draft["source"] == "TEMPLATE"
    assert "₹600" in draft["plain_english_summary"] and "Delta Freight" in draft["dispute_body"]


def test_hold_draft_asks_for_documents():
    draft = analyzer.generate_draft(invoice_no="JE-045", findings=[POD], recommendation="HUMAN_REVIEW")
    assert "on hold" in draft["dispute_subject"] and "proof of delivery" in draft["dispute_body"]


def test_clean_invoice_has_no_email():
    draft = analyzer.generate_draft(invoice_no="AR-401", findings=[], recommendation="APPROVE")
    assert draft["dispute_subject"] is None and draft["dispute_body"] is None


def test_grounding_guard_rejects_invented_amounts():
    facts = {"findings": [FUEL]}
    assert analyzer.grounded(analyzer.Draft(plain_english_summary="₹600 over; billed ₹3,000"), facts)
    assert not analyzer.grounded(analyzer.Draft(plain_english_summary="₹650 over"), facts)


def test_vendor_pattern_and_next_step():
    assert analyzer.vendor_pattern("Delta Freight", [FUEL], [[FUEL]]).startswith("Recurring")
    assert analyzer.next_step([POD], "HUMAN_REVIEW").startswith("Hold payment")
