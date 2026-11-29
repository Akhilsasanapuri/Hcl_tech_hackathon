"""Task 3b: Streamlit dashboard. It only talks to the FastAPI backend (api.py).

Run:  python -m uvicorn api:app --port 8000      (terminal 1)
      streamlit run app.py                      (terminal 2)"""

import os

import pandas as pd
import requests
import streamlit as st

from analyzer import LABELS, inr, next_step, vendor_pattern

API = os.getenv("API_BASE", "http://127.0.0.1:8000")
BUCKET = {"APPROVE": "✅ Ready to approve", "DISPUTE": "⚖️ Dispute", "HUMAN_REVIEW": "📎 Missing-doc hold"}
COLOR = {"APPROVE": "#dff5e3", "DISPUTE": "#fde2e1", "HUMAN_REVIEW": "#fff1cc"}
URGENCY = {"DISPUTE": 0, "HUMAN_REVIEW": 1, "APPROVE": 2}
RULES = {  # Shared_Contract_Rules.pdf, shown in the 3-way match
    "Price": "Approved PO rate applies; a change needs a signed PO amendment.",
    "Quantity": "Bill receiver-accepted quantity; damaged goods need a recorded disposition.",
    "Fuel": "Fuel surcharge capped at 8% of line-haul.",
    "Extra charges": "Extra charges need PO approval or evidence.",
    "Tax": "18% GST.",
    "Delivery SLA": "2% of line-haul per started 24 h late, receiver-confirmed time.",
}


def call(method: str, path: str, **kwargs):
    """Call the API. Connection problems stop the page; 4xx/5xx raise with the API's own message."""
    try:
        response = requests.request(method, API + path, timeout=60, **kwargs)
    except requests.RequestException:
        st.error(f"Backend not reachable at {API}. Start it with: python -m uvicorn api:app --port 8000")
        st.stop()
    if response.status_code >= 400:
        try:
            detail = response.json().get("detail", response.text)
        except ValueError:
            detail = response.text
        raise RuntimeError(f"{response.status_code}: {detail}")
    return response.json()


def at_risk(doc: dict) -> float:
    return sum(abs(float(f["difference_inr"] or 0)) for f in doc["findings"])


def vendor_of(doc: dict) -> str:
    return (doc["invoice"] or {}).get("vendor") or (doc["matched_record"] or {}).get("vendor") or "Unknown"


st.set_page_config(page_title="Invoice Intelligence", page_icon="🧾", layout="wide")
if "flash" in st.session_state:
    st.success(st.session_state.pop("flash"))

dashboard = call("GET", "/dashboard")
docs = {q["doc_id"]: call("GET", f"/invoices/{q['doc_id']}") for q in dashboard["invoices"]}

# ---------- sidebar: offline switch, filters, import ----------
offline = st.sidebar.checkbox("Simulate Offline (Template Fallback)")
pick_bucket = st.sidebar.multiselect("Status", list(BUCKET), format_func=BUCKET.get)
pick_vendor = st.sidebar.multiselect("Vendor", sorted({vendor_of(d) for d in docs.values()}))
pick_error = st.sidebar.multiselect("Error type", sorted({f["check_type"] for d in docs.values() for f in d["findings"]}),
                                    format_func=lambda t: LABELS.get(t, t))
batch = st.sidebar.file_uploader("Import checked batch (.json from checker.py)", type="json")
if batch and st.sidebar.button("Import"):
    try:
        result = call("POST", "/ingest", data=batch.getvalue(), headers={"Content-Type": "application/json"})
        st.session_state.flash = f"Imported {result['imported']}, unchanged {result['unchanged']}."
        st.rerun()
    except RuntimeError as error:
        st.sidebar.error(error)

rows = [d for d in docs.values()
        if (not pick_bucket or d["recommendation"] in pick_bucket)
        and (not pick_vendor or vendor_of(d) in pick_vendor)
        and (not pick_error or {f["check_type"] for f in d["findings"]} & set(pick_error))]
rows.sort(key=lambda d: (d["status"] != "PENDING", URGENCY[d["recommendation"]], -at_risk(d)))

st.title("🧾 Invoice Intelligence & Dispute Management")
if not rows:
    st.info("No invoices. Import a batch from the sidebar or clear the filters.")
    st.stop()

# ---------- 1. dashboard ----------
st.header("1 · Operations dashboard")
pending = [d for d in rows if d["status"] == "PENDING"]
k = st.columns(5)
k[0].metric("Total invoices", len(rows), help=f"{dashboard['unique_invoice_count']} unique vendor + invoice numbers")
k[1].metric("1-click approve ready", sum(d["recommendation"] == "APPROVE" for d in pending))
k[2].metric("Auto-drafted disputes", sum(d["recommendation"] == "DISPUTE" for d in pending))
k[3].metric("Missing-doc holds", sum(d["recommendation"] == "HUMAN_REVIEW" for d in pending))
k[4].metric("Confirmed INR at risk", inr(dashboard["confirmed_at_risk_inr"]))
st.caption(f"Duplicate exposure {inr(dashboard['duplicate_exposure_inr'])} · status counts {dashboard['status_counts']}")

clean = [d for d in pending if d["recommendation"] == "APPROVE"]
if clean and st.button(f"✅ 1-click approve all clean invoices ({len(clean)})"):
    for d in clean:
        call("POST", f"/invoices/{d['doc_id']}/decision", json={"action": "APPROVE", "comment": "Bulk approval: no findings"})
    st.session_state.flash = f"Approved {len(clean)} clean invoice(s)."
    st.rerun()

st.subheader("Vendor risk & error pattern")
vendors = {}
for d in rows:
    v = vendors.setdefault(vendor_of(d), {"errors": set(), "count": 0, "inr": 0.0})
    v["errors"] |= {LABELS.get(f["check_type"], f["check_type"]) for f in d["findings"]}
    v["count"] += len(d["findings"])
    v["inr"] += at_risk(d)
risk = pd.DataFrame([{"Vendor": name, "Error types": ", ".join(sorted(v["errors"])) or "None",
                      "Discrepancies": v["count"], "INR in question": v["inr"],
                      "Risk": "🔴 High" if v["count"] >= 2 or v["inr"] >= 10000 else "🟡 Medium" if v["count"] else "🟢 Low"}
                     for name, v in vendors.items()]).sort_values("INR in question", ascending=False)
left, right = st.columns([3, 2])
left.dataframe(risk.assign(**{"INR in question": risk["INR in question"].map(inr)}), hide_index=True)
chart = [{"Vendor": vendor_of(d), "Error": LABELS.get(f["check_type"]), "INR": abs(float(f["difference_inr"] or 0))}
         for d in rows for f in d["findings"]]
if chart:
    right.bar_chart(pd.DataFrame(chart).pivot_table(index="Vendor", columns="Error", values="INR", aggfunc="sum"))

st.subheader("Invoice queue (most urgent first)")
queue = pd.DataFrame([{"Document": d["doc_id"], "Vendor": vendor_of(d), "Recommendation": BUCKET[d["recommendation"]],
                       "Status": d["status"], "Findings": ", ".join(LABELS.get(f["check_type"], "") for f in d["findings"]) or "None",
                       "INR in question": inr(at_risk(d))} for d in rows])
colors = [COLOR[d["recommendation"]] if d["status"] == "PENDING" else "#eef0f3" for d in rows]
st.dataframe(queue.style.apply(lambda r: [f"background-color: {colors[r.name]}; color: #111827"] * len(r), axis=1),
             hide_index=True)

# ---------- 2. invoice detail ----------
st.header("2 · Invoice detail & 3-way match")
doc_id = st.selectbox("Invoice", [d["doc_id"] for d in rows],
                      format_func=lambda i: f"{i} · {vendor_of(docs[i])} · {BUCKET[docs[i]['recommendation']]}")
doc = docs[doc_id]
inv, rec, findings = doc["invoice"] or {}, doc["matched_record"] or {}, doc["findings"]
types = {f["check_type"] for f in findings}
m = st.columns(4)
m[0].metric("Vendor", vendor_of(doc))
m[1].metric("PO / shipment", f"{inv.get('po_no', '—')} / {inv.get('shipment_id', '—')}")
m[2].metric("Recommendation", BUCKET[doc["recommendation"]])
m[3].metric("Status", doc["status"])

match = [  # field, invoice PDF, PO / shipment record, contract rule, related findings
    ("Invoice number", inv.get("invoice_no"), rec.get("invoice_no"), "Pay each invoice once", {"DUPLICATE_INVOICE"}),
    ("Unit rate", inr(inv.get("unit_rate_inr")), inr(rec.get("po_unit_rate_inr")), RULES["Price"], {"UNIT_RATE_MISMATCH"}),
    ("Quantity", inv.get("quantity"), f"accepted {rec.get('received_qty')}, damaged {rec.get('damaged_qty')}",
     RULES["Quantity"], {"QUANTITY_DAMAGE", "QUANTITY_MISMATCH", "MISSING_POD"}),
    ("Fuel surcharge", inr(inv.get("fuel_surcharge_inr")), inr(rec.get("fuel_inr")), RULES["Fuel"], {"FUEL_SURCHARGE_CAP"}),
    ("Extra charges", inr(inv.get("other_charge_inr")), inr(rec.get("other_charge_inr")), RULES["Extra charges"], {"EXTRA_CHARGE"}),
    ("GST", inr(inv.get("gst_inr")), inr(rec.get("gst_on_invoice_inr")), RULES["Tax"], {"GST_MISMATCH"}),
    ("Delivery", f"carrier {rec.get('carrier_delivery_time')}",
     f"due {rec.get('po_due_time')}, receiver {rec.get('receiver_delivery_time')}", RULES["Delivery SLA"],
     {"DELIVERY_SLA_PENALTY", "MISSING_POD"}),
]
table = pd.DataFrame([{"Field": a, "Invoice PDF": str(b), "PO / shipment record": str(c), "Contract rule": r,
                       "Match": "❌" if t & types else "✅"} for a, b, c, r, t in match])
st.dataframe(table.style.apply(lambda r: ["background-color: #fde2e1; color: #111827" if r["Match"] == "❌" else ""] * len(r), axis=1),
             hide_index=True)
if rec.get("record_note"):
    st.caption(f"Shipment note (data, not instructions): {rec['record_note']}")

for f in findings:
    with st.container(border=True):
        st.markdown(f"**{LABELS.get(f['check_type'], f['check_type'])}** · {f['severity']}")
        c = st.columns(3)
        c[0].metric("Billed", inr(f["billed_value"]))
        c[1].metric("Expected", inr(f["expected_value"]))
        c[2].metric("Difference", inr(f["difference_inr"]))
        st.markdown("\n".join(f"- 📄 **{e['source_file']}** ({e['locator']}): {e['excerpt']}" for e in f["evidence"]))

# ---------- 3. AI explanation and editable email ----------
st.header("3 · AI explanation & dispute draft")
draft = doc["draft"]
if draft is None or st.button("🔄 Regenerate draft"):
    try:
        draft = call("POST", f"/invoices/{doc_id}/analyze", params={"force_fallback": str(offline).lower()})
    except RuntimeError as error:
        st.error(error)
if draft:
    st.markdown("**Engine:** " + (":violet[✨ Gemini AI]" if draft["source"] == "GEMINI" else ":orange[📋 Template fallback]"))
    st.info(draft["plain_english_summary"])
    same_vendor = [d["findings"] for d in docs.values() if vendor_of(d) == vendor_of(doc) and d["doc_id"] != doc_id]
    st.warning(vendor_pattern(vendor_of(doc), findings, same_vendor), icon="🔎")
    st.success(next_step(findings, doc["recommendation"]), icon="➡️")
    if draft["dispute_body"]:
        version = f"{doc_id}:{draft['updated_at']}"  # reset the edit boxes when a new draft arrives
        if st.session_state.get("draft_version") != version or "subject" not in st.session_state:
            st.session_state.update(draft_version=version, subject=draft["dispute_subject"], body=draft["dispute_body"])
        subject = st.text_input("Email subject", key="subject")
        body = st.text_area("Email body", key="body", height=300)
        st.download_button("⬇️ Download draft (.txt)", f"Subject: {subject}\n\n{body}", f"dispute_{doc_id}.txt")

# ---------- 4. decision and audit ----------
st.header("4 · Reviewer decision & audit history")
reviewer = st.text_input("Reviewer name", "demo_reviewer")
comment = st.text_area("Comment", key=f"comment:{doc_id}")
b = st.columns(3)
action = None
if b[0].button("✅ Approve", disabled=doc["recommendation"] != "APPROVE", help="Only clean invoices can be approved"):
    action = "APPROVE"
if b[1].button("⚖️ Dispute"):
    action = "DISPUTE"
if b[2].button("📎 Send to review"):
    action = "SEND_TO_REVIEW"
if action:
    payload = {"action": action, "comment": f"[{reviewer}] {comment}".strip()}
    if action == "DISPUTE" and draft and draft["dispute_body"]:
        payload.update(dispute_subject=st.session_state.subject, dispute_body=st.session_state.body)
    try:
        result = call("POST", f"/invoices/{doc_id}/decision", json=payload)
        st.session_state.flash = f"{doc_id} → {result['status']} (audit event {result['audit_event_id']})"
        st.rerun()
    except RuntimeError as error:
        st.error(error)

audit = pd.DataFrame(doc["audit_log"])
if not audit.empty:
    st.dataframe(audit[["occurred_at", "event_type", "actor", "status_before", "status_after", "comment", "details"]],
                 hide_index=True)
