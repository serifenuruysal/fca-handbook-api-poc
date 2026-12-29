import argparse
import difflib
import hashlib
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests

from ai_summariser import summarise_and_record_change

DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/fca_poc"
)
FCA_API_BASE_URL = os.getenv("FCA_API_BASE_URL", "https://api.handbook.fca.org.uk")
FCA_API_KEY = os.getenv("FCA_API_KEY", "")


def compute_sha256(text: str) -> str:
    """Returns the SHA-256 hex digest of whitespace-normalized rule text."""
    normalized = " ".join(text.strip().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def generate_unified_diff(old_text: str, new_text: str, rule_ref: str) -> str:
    """Produces a line-by-line unified diff between previous and current rule text."""
    diff = difflib.unified_diff(
        old_text.splitlines(),
        new_text.splitlines(),
        fromfile=f"{rule_ref} (previous)",
        tofile=f"{rule_ref} (current)",
        lineterm="",
    )
    return "\n".join(diff)


def fetch_fca_module_rules(module_code: str) -> List[Dict[str, Any]]:
    """
    Fetches rules for `module_code` from the FCA Handbook API.

    Note: The endpoint URL and JSON mapping below are placeholders and must be adapted
    to match the official FCA Handbook API documentation and response schema.
    """
    if not FCA_API_KEY or os.getenv("FCA_DEMO_MODE", "").lower() == "mock":
        print("[INFO] Using local mock FCA payload (set FCA_API_KEY to query live API).")
        return [
            {
                "rule_ref": "COBS 4.2.1R",
                "module_code": module_code,
                "text": (
                    "A firm must ensure that a communication or a financial promotion "
                    "is fair, clear and not misleading.\n"
                    "For retail clients, firms must include prominent risk warnings "
                    "before any call to action is displayed."
                ),
                "effective_from": datetime.now(timezone.utc).isoformat(),
            }
        ]

    headers = {
        "Authorization": f"Bearer {FCA_API_KEY}",
        "Accept": "application/json",
    }
    url = f"{FCA_API_BASE_URL}/v1/handbook/{module_code}"

    response = requests.get(url, headers=headers, timeout=30)
    response.raise_for_status()
    data = response.json()
    return data.get("rules", [])


def process_rule(
    conn, rule: Dict[str, Any], actor: str = "system:cron-worker"
) -> Optional[Dict[str, Any]]:
    """
    Processes a single FCA rule with SHA-256 change detection, immutable snapshotting,
    unified diff generation, internal control traceability, and append-only audit events.

    Returns change context dict if a new diff was recorded; otherwise None.
    """
    rule_ref: str = rule["rule_ref"]
    module_code: str = rule["module_code"]
    raw_text: str = rule["text"]
    effective_from: Optional[str] = rule.get("effective_from")
    content_hash: str = compute_sha256(raw_text)

    from psycopg2.extras import Json, RealDictCursor

    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """
            SELECT id, version_number, content_hash, raw_text
            FROM fca_rule_snapshots
            WHERE rule_ref = %s
            ORDER BY version_number DESC
            LIMIT 1
            """,
            (rule_ref,),
        )
        latest = cur.fetchone()

        if latest and latest["content_hash"] == content_hash:
            print(f"[SKIP] {rule_ref} unchanged (hash: {content_hash[:8]}...).")
            return None

        next_version = 1 if not latest else latest["version_number"] + 1
        previous_snapshot_id = None if not latest else latest["id"]
        previous_text = "" if not latest else latest["raw_text"]

        cur.execute(
            """
            INSERT INTO fca_rule_snapshots (
                rule_ref, module_code, version_number, content_hash,
                raw_text, raw_payload, effective_from
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                rule_ref,
                module_code,
                next_version,
                content_hash,
                raw_text,
                Json(rule),
                effective_from,
            ),
        )
        current_snapshot_id = cur.fetchone()["id"]

        cur.execute(
            """
            INSERT INTO audit_events (event_type, rule_ref, actor, metadata)
            VALUES ('RULE_INGESTED', %s, %s, %s)
            """,
            (
                rule_ref,
                actor,
                Json({"version": next_version, "content_hash": content_hash}),
            ),
        )

        if not latest:
            print(f"[NEW] {rule_ref} v1 archived.")
            return None

        diff_text = generate_unified_diff(previous_text, raw_text, rule_ref)

        cur.execute(
            """
            INSERT INTO rule_changes (
                rule_ref, previous_snapshot_id, current_snapshot_id, diff_text
            )
            VALUES (%s, %s, %s, %s)
            RETURNING id
            """,
            (rule_ref, previous_snapshot_id, current_snapshot_id, diff_text),
        )
        rule_change_id = str(cur.fetchone()["id"])

        cur.execute(
            """
            INSERT INTO audit_events (event_type, rule_ref, rule_change_id, actor, metadata)
            VALUES ('DIFF_DETECTED', %s, %s, %s, %s)
            """,
            (
                rule_ref,
                rule_change_id,
                actor,
                Json(
                    {
                        "from_version": latest["version_number"],
                        "to_version": next_version,
                    }
                ),
            ),
        )

        cur.execute(
            """
            SELECT ic.id, ic.control_code, ic.owner_team
            FROM rule_control_mappings rcm
            JOIN internal_controls ic ON ic.id = rcm.control_id
            WHERE rcm.rule_ref = %s
            """,
            (rule_ref,),
        )
        impacted_controls = [dict(row) for row in cur.fetchall()]

        for ctrl in impacted_controls:
            cur.execute(
                """
                INSERT INTO audit_events (
                    event_type, rule_ref, rule_change_id, control_id, actor, metadata
                )
                VALUES ('CONTROL_IMPACTED', %s, %s, %s, %s, %s)
                """,
                (
                    rule_ref,
                    rule_change_id,
                    ctrl["id"],
                    actor,
                    Json(
                        {
                            "control_code": ctrl["control_code"],
                            "owner_team": ctrl["owner_team"],
                        }
                    ),
                ),
            )
            print(
                f"[ALERT] {rule_ref} change impacted control: "
                f"{ctrl['control_code']} ({ctrl['owner_team']})"
            )

        print(f"[UPDATED] {rule_ref} v{latest['version_number']} -> v{next_version} recorded.")
        return {
            "rule_change_id": rule_change_id,
            "rule_ref": rule_ref,
            "diff_text": diff_text,
            "impacted_controls": impacted_controls,
        }


def run_ingestion(module_code: str = "COBS", skip_ai: bool = False) -> None:
    rules = fetch_fca_module_rules(module_code)
    if not rules:
        print(f"[INFO] No rules returned for module {module_code}.")
        return

    import psycopg2

    with psycopg2.connect(DATABASE_URL) as conn:
        for rule in rules:
            change_ctx = None
            try:
                change_ctx = process_rule(conn, rule)
                conn.commit()
            except Exception as exc:
                conn.rollback()
                print(f"[ERROR] Failed ingesting {rule.get('rule_ref')}: {exc}")
                continue

            if change_ctx and not skip_ai:
                try:
                    result = summarise_and_record_change(
                        conn,
                        rule_change_id=change_ctx["rule_change_id"],
                        rule_ref=change_ctx["rule_ref"],
                        diff_text=change_ctx["diff_text"],
                        impacted_controls=change_ctx["impacted_controls"],
                    )
                    conn.commit()
                    print(
                        f"[AI] {change_ctx['rule_ref']} summarised "
                        f"(model={result['model_version']}, "
                        f"quote_verified={result['quote_verified']})"
                    )
                except Exception as exc:
                    conn.rollback()
                    print(f"[WARN] AI summary failed for {change_ctx['rule_ref']}: {exc}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="FCA Handbook API Ingestion Worker")
    parser.add_argument("--module", default="COBS", help="FCA module code (e.g. COBS, SYSC)")
    parser.add_argument("--skip-ai", action="store_true", help="Skip LLM summarisation step")
    args = parser.parse_args()
    run_ingestion(module_code=args.module, skip_ai=args.skip_ai)
