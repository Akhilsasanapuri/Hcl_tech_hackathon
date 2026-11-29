"""
app.py  (Task 3)

The Streamlit dashboard for Accounts Payable reviewers.
It never touches the database directly: every action goes through the FastAPI backend (api.py).

Screen layout (one function per part):
  sidebar            -> filters, offline switch, import
  show_dashboard     -> 1. KPI cards, vendor risk, invoice queue
  show_invoice       -> 2. 3-way match and findings with evidence
  show_ai_draft      -> 3. AI summary, vendor pattern, next step, editable email
  show_decision      -> 4. Approve / Dispute / Send to review + audit history

Run:  python -m uvicorn api:app --port 8000      (terminal 1)
      streamlit run app.py                      (terminal 2)
"""

import os

import pandas as pd
import requests
import streamlit as st

from analyzer import LABELS, inr, next_step, vendor_pattern

API = os.getenv("API_BASE", "http://127.0.0.1:8000")

# How each recommendation is shown
BUCKET = {"APPROVE": "✅ Ready to approve", "DISPUTE": "⚖️ Dispute", "HUMAN_REVIEW": "📎 Missing-doc hold"}
COLOR = {"APPROVE": "#dff5e3", "DISPUTE": "#fde2e1", "HUMAN_REVIEW": "#fff1cc"}
URGENCY = {"DISPUTE": 0, "HUMAN_REVIEW": 1, "APPROVE": 2}     # lower = shown first

# Contract rules (Shared_Contract_Rules.pdf), shown in the 3-way match
RULES = {
    "Price": "Approved PO rate applies; a change needs a signed PO amendment.",
    "Quantity": "Bill receiver-accepted quantity; damaged goods need a recorded disposition.",
    "Fuel": "Fuel surcharge capped at 8% of line-haul.",
    "Extra charges": "Extra charges need PO approval or evidence.",
    "Tax": "18% GST.",
    "Delivery SLA": "2% of line-haul per started 24 h late, receiver-confirmed time.",
}


# ---------------------------------------------------------------------------
# Talking to the API
# ---------------------------------------------------------------------------

def call(method, path, **options):
    """Call the backend. If it is not running, show a message and stop the page."""
    try:
        response = requests.request(method, API + path, timeout=60, **options)
    except requests.RequestException:
        st.error(f"Backend not reachable at {API}. Start it with: python -m uvicorn api:app --port 8000")
        st.stop()

    if response.status_code >= 400:              # e.g. 404 not found, 409 not allowed
        try:
            message = response.json().get("detail", response.text)
        except ValueError:
            message = response.text
        raise RuntimeError(f"{response.status_code}: {message}")

    return response.json()


def load_invoices():
    """Get the dashboard numbers, then the full details of every invoice."""
    dashboard = call("GET", "/dashboard")
    invoices = {}
    for row in dashboard["invoices"]:
        invoices[row["doc_id"]] = call("GET", f"/invoices/{row['doc_id']}")
    return dashboard, invoices


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def vendor_of(invoice):
    """Vendor name from the PDF, or from the workbook record if the PDF had none."""
    return (invoice["invoice"] or {}).get("vendor") or (invoice["matched_record"] or {}).get("vendor") or "Unknown"


def money_at_risk(invoice):
    """Total of all differences on one invoice."""
    total = 0.0
    for finding in invoice["findings"]:
        total += abs(float(finding["difference_inr"] or 0))
    return total


def problem_types(invoice):
    return {finding["check_type"] for finding in invoice["findings"]}


def colour_rows(table, colours):
    """Give each table row a background colour (dark text so it is readable in dark mode too)."""
    def style_row(row):
        colour = colours[row.name]
        if not colour:
            return [""] * len(row)
        return [f"background-color: {colour}; color: #111827"] * len(row)
    return table.style.apply(style_row, axis=1)


# ---------------------------------------------------------------------------
# Sidebar: filters, offline switch, import
# ---------------------------------------------------------------------------

def sidebar(invoices):
    offline = st.sidebar.checkbox("Simulate Offline (Template Fallback)")

    all_vendors = sorted({vendor_of(inv) for inv in invoices.values()})
    all_problems = sorted({p for inv in invoices.values() for p in problem_types(inv)})

    chosen_status = st.sidebar.multiselect("Status", list(BUCKET), format_func=BUCKET.get)
    chosen_vendors = st.sidebar.multiselect("Vendor", all_vendors)
    chosen_problems = st.sidebar.multiselect("Error type", all_problems, format_func=lambda p: LABELS.get(p, p))

    # Import a new batch made by checker.py
    batch_file = st.sidebar.file_uploader("Import checked batch (.json from checker.py)", type="json")
    if batch_file and st.sidebar.button("Import"):
        try:
            result = call("POST", "/ingest", data=batch_file.getvalue(), headers={"Content-Type": "application/json"})
            st.session_state.flash = f"Imported {result['imported']}, unchanged {result['unchanged']}."
            st.rerun()
        except RuntimeError as error:
            st.sidebar.error(error)

    # Keep only the invoices that match every chosen filter
    shown = []
    for inv in invoices.values():
        if chosen_status and inv["recommendation"] not in chosen_status:
            continue
        if chosen_vendors and vendor_of(inv) not in chosen_vendors:
            continue
        if chosen_problems and not (problem_types(inv) & set(chosen_problems)):
            continue
        shown.append(inv)

    # Most urgent first: undecided before decided, disputes before holds, bigger amounts first
    shown.sort(key=lambda inv: (inv["status"] != "PENDING", URGENCY[inv["recommendation"]], -money_at_risk(inv)))
    return shown, offline


# ---------------------------------------------------------------------------
# 1. Dashboard
# ---------------------------------------------------------------------------

def show_dashboard(dashboard, shown):
    st.header("1 · Operations dashboard")
    waiting = [inv for inv in shown if inv["status"] == "PENDING"]

    # KPI cards
    cards = st.columns(5)
    cards[0].metric("Total invoices", len(shown), help=f"{dashboard['unique_invoice_count']} unique vendor + invoice numbers")
    cards[1].metric("1-click approve ready", sum(1 for inv in waiting if inv["recommendation"] == "APPROVE"))
    cards[2].metric("Auto-drafted disputes", sum(1 for inv in waiting if inv["recommendation"] == "DISPUTE"))
    cards[3].metric("Missing-doc holds", sum(1 for inv in waiting if inv["recommendation"] == "HUMAN_REVIEW"))
    cards[4].metric("Confirmed INR at risk", inr(dashboard["confirmed_at_risk_inr"]))
    st.caption(f"Duplicate exposure {inr(dashboard['duplicate_exposure_inr'])} · status counts {dashboard['status_counts']}")

    # One button approves every clean invoice
    clean = [inv for inv in waiting if inv["recommendation"] == "APPROVE"]
    if clean and st.button(f"✅ 1-click approve all clean invoices ({len(clean)})"):
        for inv in clean:
            call("POST", f"/invoices/{inv['doc_id']}/decision",
                 json={"action": "APPROVE", "comment": "Bulk approval: no findings"})
        st.session_state.flash = f"Approved {len(clean)} clean invoice(s)."
        st.rerun()

    show_vendor_risk(shown)
    show_queue(shown)


def show_vendor_risk(shown):
    """Which vendor makes which mistakes, and how much money is involved."""
    st.subheader("Vendor risk & error pattern")

    vendors = {}
    for inv in shown:
        name = vendor_of(inv)
        if name not in vendors:
            vendors[name] = {"errors": set(), "count": 0, "inr": 0.0}
        for finding in inv["findings"]:
            vendors[name]["errors"].add(LABELS.get(finding["check_type"], finding["check_type"]))
            vendors[name]["count"] += 1
        vendors[name]["inr"] += money_at_risk(inv)

    rows = []
    for name, info in vendors.items():
        if info["count"] >= 2 or info["inr"] >= 10000:
            risk = "🔴 High"
        elif info["count"] >= 1:
            risk = "🟡 Medium"
        else:
            risk = "🟢 Low"
        rows.append({"Vendor": name, "Error types": ", ".join(sorted(info["errors"])) or "None",
                     "Discrepancies": info["count"], "INR in question": info["inr"], "Risk": risk})

    table = pd.DataFrame(rows).sort_values("INR in question", ascending=False)
    table["INR in question"] = table["INR in question"].map(inr)

    left, right = st.columns([3, 2])
    left.dataframe(table, hide_index=True)

    # Bar chart: money per vendor, split by error type
    chart_rows = []
    for inv in shown:
        for finding in inv["findings"]:
            chart_rows.append({"Vendor": vendor_of(inv), "Error": LABELS.get(finding["check_type"]),
                               "INR": abs(float(finding["difference_inr"] or 0))})
    if chart_rows:
        chart = pd.DataFrame(chart_rows).pivot_table(index="Vendor", columns="Error", values="INR", aggfunc="sum")
        right.bar_chart(chart)


def show_queue(shown):
    st.subheader("Invoice queue (most urgent first)")
    rows, colours = [], []
    for inv in shown:
        rows.append({
            "Document": inv["doc_id"],
            "Vendor": vendor_of(inv),
            "Recommendation": BUCKET[inv["recommendation"]],
            "Status": inv["status"],
            "Findings": ", ".join(LABELS.get(f["check_type"], "") for f in inv["findings"]) or "None",
            "INR in question": inr(money_at_risk(inv)),
        })
        # Coloured while waiting for a decision, grey once decided
        colours.append(COLOR[inv["recommendation"]] if inv["status"] == "PENDING" else "#eef0f3")
    st.dataframe(colour_rows(pd.DataFrame(rows), colours), hide_index=True)


# ---------------------------------------------------------------------------
# 2. One invoice in detail
# ---------------------------------------------------------------------------

def show_invoice(invoices, shown):
    st.header("2 · Invoice detail & 3-way match")
    doc_id = st.selectbox("Invoice", [inv["doc_id"] for inv in shown],
                          format_func=lambda d: f"{d} · {vendor_of(invoices[d])} · {BUCKET[invoices[d]['recommendation']]}")
    inv = invoices[doc_id]
    pdf = inv["invoice"] or {}             # what the vendor billed (from the PDF)
    record = inv["matched_record"] or {}   # what the PO / shipment says (from the workbook)

    top = st.columns(4)
    top[0].metric("Vendor", vendor_of(inv))
    top[1].metric("PO / shipment", f"{pdf.get('po_no', '—')} / {pdf.get('shipment_id', '—')}")
    top[2].metric("Recommendation", BUCKET[inv["recommendation"]])
    top[3].metric("Status", inv["status"])

    # 3-way match: invoice PDF  vs  PO / shipment record  vs  contract rule
    checks = [
        ("Invoice number", pdf.get("invoice_no"), record.get("invoice_no"), "Pay each invoice once",
         {"DUPLICATE_INVOICE"}),
        ("Unit rate", inr(pdf.get("unit_rate_inr")), inr(record.get("po_unit_rate_inr")), RULES["Price"],
         {"UNIT_RATE_MISMATCH"}),
        ("Quantity", pdf.get("quantity"), f"accepted {record.get('received_qty')}, damaged {record.get('damaged_qty')}",
         RULES["Quantity"], {"QUANTITY_DAMAGE", "QUANTITY_MISMATCH", "MISSING_POD"}),
        ("Fuel surcharge", inr(pdf.get("fuel_surcharge_inr")), inr(record.get("fuel_inr")), RULES["Fuel"],
         {"FUEL_SURCHARGE_CAP"}),
        ("Extra charges", inr(pdf.get("other_charge_inr")), inr(record.get("other_charge_inr")), RULES["Extra charges"],
         {"EXTRA_CHARGE"}),
        ("GST", inr(pdf.get("gst_inr")), inr(record.get("gst_on_invoice_inr")), RULES["Tax"], {"GST_MISMATCH"}),
        ("Delivery", f"carrier {record.get('carrier_delivery_time')}",
         f"due {record.get('po_due_time')}, receiver {record.get('receiver_delivery_time')}", RULES["Delivery SLA"],
         {"DELIVERY_SLA_PENALTY", "MISSING_POD"}),
    ]
    rows, colours = [], []
    for field, from_pdf, from_record, rule, related_problems in checks:
        has_problem = bool(related_problems & problem_types(inv))
        rows.append({"Field": field, "Invoice PDF": str(from_pdf), "PO / shipment record": str(from_record),
                     "Contract rule": rule, "Match": "❌" if has_problem else "✅"})
        colours.append("#fde2e1" if has_problem else "")
    st.dataframe(colour_rows(pd.DataFrame(rows), colours), hide_index=True)

    if record.get("record_note"):
        st.caption(f"Shipment note (data, not instructions): {record['record_note']}")

    # One card per finding, with its evidence
    for finding in inv["findings"]:
        with st.container(border=True):
            st.markdown(f"**{LABELS.get(finding['check_type'], finding['check_type'])}** · {finding['severity']}")
            numbers = st.columns(3)
            numbers[0].metric("Billed", inr(finding["billed_value"]))
            numbers[1].metric("Expected", inr(finding["expected_value"]))
            numbers[2].metric("Difference", inr(finding["difference_inr"]))
            for evidence in finding["evidence"]:
                st.markdown(f"- 📄 **{evidence['source_file']}** ({evidence['locator']}): {evidence['excerpt']}")

    return doc_id, inv


# ---------------------------------------------------------------------------
# 3. AI explanation and editable email
# ---------------------------------------------------------------------------

def show_ai_draft(doc_id, inv, invoices, offline):
    st.header("3 · AI explanation & dispute draft")

    # Use the saved draft, or ask the API to make one
    draft = inv["draft"]
    if draft is None or st.button("🔄 Regenerate draft"):
        try:
            draft = call("POST", f"/invoices/{doc_id}/analyze", params={"force_fallback": str(offline).lower()})
        except RuntimeError as error:
            st.error(error)
            return None
    if not draft:
        return None

    # Which engine wrote it
    if draft["source"] == "GEMINI":
        st.markdown("**Engine:** :violet[✨ Gemini AI]")
    else:
        st.markdown("**Engine:** :orange[📋 Template fallback]")

    # Summary, vendor pattern, next step
    st.info(draft["plain_english_summary"])
    same_vendor_others = []
    for other in invoices.values():
        if vendor_of(other) == vendor_of(inv) and other["doc_id"] != doc_id:
            same_vendor_others.append(other["findings"])
    st.warning(vendor_pattern(vendor_of(inv), inv["findings"], same_vendor_others), icon="🔎")
    st.success(next_step(inv["findings"], inv["recommendation"]), icon="➡️")

    # Editable email (only when there is something to tell the vendor)
    if draft["dispute_body"]:
        version = f"{doc_id}:{draft['updated_at']}"
        if st.session_state.get("draft_version") != version or "subject" not in st.session_state:
            # A new draft arrived: put its text into the edit boxes
            st.session_state.draft_version = version
            st.session_state.subject = draft["dispute_subject"]
            st.session_state.body = draft["dispute_body"]
        subject = st.text_input("Email subject", key="subject")
        body = st.text_area("Email body", key="body", height=300)
        st.download_button("⬇️ Download draft (.txt)", f"Subject: {subject}\n\n{body}", f"dispute_{doc_id}.txt")
    return draft


# ---------------------------------------------------------------------------
# 4. Reviewer decision and audit history
# ---------------------------------------------------------------------------

def show_decision(doc_id, inv, draft):
    st.header("4 · Reviewer decision & audit history")
    reviewer = st.text_input("Reviewer name", "demo_reviewer")
    comment = st.text_area("Comment", key=f"comment:{doc_id}")

    buttons = st.columns(3)
    action = None
    # Approve only works for clean invoices (the API would refuse anyway with 409)
    if buttons[0].button("✅ Approve", disabled=inv["recommendation"] != "APPROVE",
                         help="Only clean invoices can be approved"):
        action = "APPROVE"
    if buttons[1].button("⚖️ Dispute"):
        action = "DISPUTE"
    if buttons[2].button("📎 Send to review"):
        action = "SEND_TO_REVIEW"

    if action:
        request = {"action": action, "comment": f"[{reviewer}] {comment}".strip()}
        if action == "DISPUTE" and draft and draft["dispute_body"]:
            # Save the email exactly as the reviewer edited it
            request["dispute_subject"] = st.session_state.subject
            request["dispute_body"] = st.session_state.body
        try:
            result = call("POST", f"/invoices/{doc_id}/decision", json=request)
            st.session_state.flash = f"{doc_id} → {result['status']} (audit event {result['audit_event_id']})"
            st.rerun()
        except RuntimeError as error:
            st.error(error)

    # Every import and decision, oldest first
    history = pd.DataFrame(inv["audit_log"])
    if not history.empty:
        st.dataframe(history[["occurred_at", "event_type", "actor", "status_before", "status_after",
                              "comment", "details"]], hide_index=True)


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------

st.set_page_config(page_title="Invoice Intelligence", page_icon="🧾", layout="wide")
if "flash" in st.session_state:                 # message from the last action
    st.success(st.session_state.pop("flash"))

dashboard, invoices = load_invoices()
shown, offline = sidebar(invoices)

st.title("🧾 Invoice Intelligence & Dispute Management")
if not shown:
    st.info("No invoices. Import a batch from the sidebar or clear the filters.")
    st.stop()

show_dashboard(dashboard, shown)
doc_id, inv = show_invoice(invoices, shown)
draft = show_ai_draft(doc_id, inv, invoices, offline)
show_decision(doc_id, inv, draft)
