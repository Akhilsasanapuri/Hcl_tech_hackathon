# Hcl_tech_hackathon

## Run the local invoice review API

From the repository root in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn api:app --host 127.0.0.1 --port 8000
```

The API creates `invoices.db` on startup. Set `INVOICE_DB_PATH` before starting the server to use another database. Open [Swagger UI](http://127.0.0.1:8000/docs) to try the endpoints.

## Try the DF-220 fixture

In a second PowerShell window, run these commands from the repository root:

```powershell
Invoke-RestMethod 'http://127.0.0.1:8000/ingest' -Method Post -ContentType 'application/json' -InFile '.\fixtures\df220.json'
Invoke-RestMethod 'http://127.0.0.1:8000/invoices/DF-220.pdf'
Invoke-RestMethod 'http://127.0.0.1:8000/invoices/DF-220.pdf/analyze' -Method Post
Invoke-RestMethod 'http://127.0.0.1:8000/invoices/DF-220.pdf/decision' -Method Post -ContentType 'application/json' -Body '{"action":"DISPUTE","comment":"Fuel surcharge exceeds the contract cap","dispute_body":"Please issue a corrected invoice."}'
Invoke-RestMethod 'http://127.0.0.1:8000/dashboard'
```

## Integration

- **Checks → API.** Send an `invoices` array to `POST /ingest`. Each record has a `doc_id`, parsed `invoice`, `matched_record`, and `findings` with evidence. The fixture shows the format. Set `INVOICE_DATA_JSON` before starting the app to allow a bodyless import from a local JSON file. Records with missing invoice or matching data route to human review. An identical import is a no-op. A changed document under an existing ID returns `409` and rolls back the batch.
- **API → UI.** `GET /dashboard` returns the invoice queue and counts. `GET /invoices/{doc_id}` returns the records, findings, current draft, and audit log. `POST /invoices/{doc_id}/decision` accepts `APPROVE`, `DISPUTE`, or `SEND_TO_REVIEW` plus an optional comment. Include `dispute_subject` and `dispute_body` when submitting edited text. The API logs the submitted wording under `demo_reviewer`.
- **AI → API.** `POST /invoices/{doc_id}/analyze` calls `analyzer.generate_draft(invoice_no=..., findings=..., recommendation=...)` when the adapter is available. The adapter returns `plain_english_summary` with optional `dispute_subject` and `dispute_body`. If the adapter fails or is absent, the endpoint saves a template response with `source: TEMPLATE`.
