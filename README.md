# FCA Handbook API — Regulatory Diff, Traceability & Audit Trail PoC

A reference proof-of-concept showing how to turn the UK **FCA Handbook API** into an auditable compliance workflow rather than a black-box scraper.

> **Sandbox Notice:** The public Streamlit demo has **no authentication enabled**. Anyone with the URL can record `COMPLIANCE_REVIEWED` sign-off events in the demo database. Do not store confidential or production regulatory records in it.

## What Makes This Architecture Compliance-Ready?

1. **Immutable Snapshot Archive (`fca_rule_snapshots`)** — Because the FCA Handbook API serves current/future rules without full historical versioning, every rule change detected via normalized `SHA-256` hashing is appended as a new immutable row (enforced by PostgreSQL `BEFORE UPDATE OR DELETE` triggers).
2. **Rule-to-Control Traceability (`internal_controls`, `rule_control_mappings`)** — Maps specific FCA rule references (e.g. `COBS 4.2.1R`, `PRIN 2A.4.1R`) directly to internal policies and owner teams (`POL-102`, `POL-205`).
3. **Grounded Structured AI Summary (`ai_summariser.py`)** — Produces strict JSON output (`change_type`, `plain_english_summary`, `exact_quote_added`, `suggested_action`) and runs a deterministic substring check (`quote_verified`) to verify quotes actually appear in added diff lines. Supports `mock` (zero-cost local demo), `openai`, and `anthropic`.
4. **Append-Only Audit Trail (`audit_events`)** — Records `RULE_INGESTED`, `DIFF_DETECTED`, `CONTROL_IMPACTED`, `AI_SUMMARY_GENERATED`, and human `COMPLIANCE_REVIEWED` sign-off events.

## Free Cloud Deployment (Neon + Streamlit Community Cloud — No Docker Needed)

1. **Push this repository to GitHub** (see commands below). `.gitignore` already excludes `.env` and `.streamlit/secrets.toml`.
2. **Create a free PostgreSQL database on Neon** (PostgreSQL 13+) and copy the full `DATABASE_URL` (including `?sslmode=require`).
3. **Run `schema.sql` once** in the Neon **SQL Editor** (paste the full contents of `schema.sql` and execute).
4. **Seed demo records once from your local machine** (`LLM_PROVIDER=mock` requires no paid API key):
   ```bash
   pip install -r requirements.txt
   ```
   * **macOS / Linux:**
     ```bash
     DATABASE_URL="YOUR_NEON_DATABASE_URL" LLM_PROVIDER=mock python seed_demo.py
     ```
   * **Windows (PowerShell):**
     ```powershell
     $env:DATABASE_URL="YOUR_NEON_DATABASE_URL"; $env:LLM_PROVIDER="mock"; python seed_demo.py
     ```
5. **Deploy on Streamlit Community Cloud:**
   * Connect your GitHub repository and select `app.py` as the main file path.
   * Under **Settings → Secrets**, add:
     ```toml
     DATABASE_URL = "YOUR_NEON_DATABASE_URL"
     ```
   * Deploy. `app.py` reads `DATABASE_URL` from environment variables first, then falls back to `st.secrets["DATABASE_URL"]`.

## Push This Project to Your GitHub

Create an empty repository on GitHub first, then run inside the project directory:

```bash
git init
git add .
git commit -m "Initial commit: FCA Handbook API compliance diff & audit PoC"
git branch -M main
git remote add origin https://github.com/<your-username>/<repo-name>.git
git push -u origin main
```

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
