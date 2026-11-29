# Task 3: AI drafts and dashboard

| File | What it does |
|---|---|
| `analyzer.py` | `generate_draft(invoice_no=..., findings=..., recommendation=...)` → `plain_english_summary`, `dispute_subject`, `dispute_body`, `source`. Gemini writes the words; a grounding guard rejects any ₹ amount not in the findings; no key / offline / error → template (`source: TEMPLATE`). Also `inr()`, `next_step()`, `vendor_pattern()` for the dashboard. |
| `app.py` | Streamlit dashboard on the Task 2 API: KPIs, vendor risk, queue, 3-way match, evidence, AI draft (editable), approve / dispute / review, audit log. |

**Packages:** `streamlit pandas requests langchain-google-genai python-dotenv` (+ `pytest` for tests).

**Run:** start the API (`python -m uvicorn api:app --port 8000`), then `streamlit run app.py`.
Optional: copy `.env.example` to `.env` and set `GOOGLE_API_KEY`.

**Needs from Task 2 (`api.py` on main), 3 small changes in `_generate_draft` / `analyze`:**
pass `invoice=detail["invoice"]` and `force_fallback`, add `force_fallback: bool = False` to the analyze route,
and save `source = draft.get("source")` instead of always `"GEMINI"`.

**Test:** `python -m pytest -q tests/test_analyzer.py`
