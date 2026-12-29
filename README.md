# FCA Handbook API — Regulatory Diff, Traceability & Audit Trail PoC

A reference proof-of-concept showing how to turn the UK **FCA Handbook API** into an auditable compliance workflow rather than a black-box scraper.

> **Sandbox Notice:** The public Streamlit demo has **no authentication enabled**. Anyone with the URL can record `COMPLIANCE_REVIEWED` sign-off events in the demo database. Do not store confidential or production regulatory records in it.

## What Makes This Architecture Compliance-Ready?

1. **Immutable Snapshot Archive (`fca_rule_snapshots`)** — Because the FCA Handbook API serves current/future rules without full historical versioning, every rule change detected via normalized `SHA-256` hashing is appended as a new immutable row (enforced by PostgreSQL `BEFORE UPDATE OR DELETE` triggers).
2. **Rule-to-Control Traceability (`internal_controls`, `rule_control_mappings`)** — Maps specific FCA rule references (e.g. `COBS 4.2.1R`, `PRIN 2A.4.1R`) directly to internal policies and owner teams (`POL-102`, `POL-205`).
3. **Grounded Structured AI Summary (`ai_summariser.py`)** — Produces strict JSON output (`change_type`, `plain_english_summary`, `exact_quote_added`, `suggested_action`) and runs a deterministic substring check (`quote_verified`) to verify quotes actually appear in added diff lines. Supports `mock` (zero-cost local demo), `openai`, and `anthropic`.
4. **Append-Only Audit Trail (`audit_events`)** — Records `RULE_INGESTED`, `DIFF_DETECTED`, `CONTROL_IMPACTED`, `AI_SUMMARY_GENERATED`, and human `COMPLIANCE_REVIEWED` sign-off events.



## Local Quickstart (One Command with Docker)

```bash
docker compose up --build
```

Then open **http://localhost:8501** in your browser.
By default, `LLM_PROVIDER=mock` and `FCA_DEMO_MODE=mock` are enabled so the demo seeds realistic `v1 -> v2` transitions (`COBS 4.2.1R` and `PRIN 2A.4.1R`) with zero external API keys.

## Local Python Setup (Without Docker for the App)

1. Start PostgreSQL and load `schema.sql`:
   ```bash
   docker compose up -d db
   ```
2. Install dependencies:
   ```bash
   python -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
3. Configure environment and seed demo data:
   ```bash
   cp .env.example .env
   export DATABASE_URL="postgresql://postgres:postgres@localhost:5432/fca_poc"
   python seed_demo.py
   streamlit run app.py
   ```

## Switching to a Real LLM Provider

Uncomment either `openai` or `anthropic` in `requirements.txt`, install it, and set:

```bash
export LLM_PROVIDER=openai   # or anthropic
export LLM_MODEL=<your-active-model-id>
export OPENAI_API_KEY=...    # or ANTHROPIC_API_KEY=...
```

> **Note on FCA Handbook API integration:** `fetch_fca_module_rules` in `ingest_worker.py` uses a placeholder endpoint path (`/v1/handbook/{module_code}`) and response shape. Adapt that single function to match the official FCA Handbook API documentation when connecting your API key.

## Running Unit Tests

```bash
python -m unittest discover -s tests -v
```
