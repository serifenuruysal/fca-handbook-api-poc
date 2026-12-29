"""
Idempotent demo seeder for the FCA Handbook API PoC.
Populates realistic v1 -> v2 rule transitions using the exact ingestion + AI summary pipeline
(defaults to LLM_PROVIDER=mock so it runs with zero external API keys).
"""

import os
from datetime import datetime, timezone

import psycopg2

from ai_summariser import summarise_and_record_change
from ingest_worker import DATABASE_URL, process_rule

DEMO_RULES = [
    {
        "rule_ref": "COBS 4.2.1R",
        "module_code": "COBS",
        "v1_text": (
            "A firm must ensure that a communication or a financial promotion "
            "is fair, clear and not misleading.\n"
            "Communications must accurately describe key product features."
        ),
        "v2_text": (
            "A firm must ensure that a communication or a financial promotion "
            "is fair, clear and not misleading.\n"
            "Communications must accurately describe key product features.\n"
            "For retail clients, firms must include a prominent risk warning "
            "immediately before any call to action."
        ),
        "effective_from": datetime(2026, 9, 1, tzinfo=timezone.utc).isoformat(),
    },
    {
        "rule_ref": "PRIN 2A.4.1R",
        "module_code": "PRIN",
        "v1_text": (
            "A firm must ensure there is a reasonable relationship between the "
            "total price a retail customer pays and the benefits provided."
        ),
        "v2_text": (
            "A firm must ensure there is a reasonable relationship between the "
            "total price a retail customer pays and the benefits provided.\n"
            "Firms must document annual fair value assessment outcomes and escalate "
            "outliers to senior management within 30 days."
        ),
        "effective_from": datetime(2026, 10, 15, tzinfo=timezone.utc).isoformat(),
    },
]


def seed() -> None:
    provider = os.getenv("LLM_PROVIDER", "mock").lower()
    with psycopg2.connect(DATABASE_URL) as conn:
        for item in DEMO_RULES:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) FROM fca_rule_snapshots WHERE rule_ref = %s",
                    (item["rule_ref"],),
                )
                existing_count = cur.fetchone()[0]

            if existing_count > 0:
                print(f"[SKIP] {item['rule_ref']} already has {existing_count} snapshot(s).")
                continue

            v1_payload = {
                "rule_ref": item["rule_ref"],
                "module_code": item["module_code"],
                "text": item["v1_text"],
                "effective_from": item["effective_from"],
                "source": "demo-seed-v1",
            }
            v2_payload = {
                "rule_ref": item["rule_ref"],
                "module_code": item["module_code"],
                "text": item["v2_text"],
                "effective_from": item["effective_from"],
                "source": "demo-seed-v2",
            }

            process_rule(conn, v1_payload, actor="system:demo-seeder")
            conn.commit()

            change_ctx = process_rule(conn, v2_payload, actor="system:demo-seeder")
            conn.commit()

            if change_ctx:
                result = summarise_and_record_change(
                    conn,
                    rule_change_id=change_ctx["rule_change_id"],
                    rule_ref=change_ctx["rule_ref"],
                    diff_text=change_ctx["diff_text"],
                    impacted_controls=change_ctx["impacted_controls"],
                    provider=provider,
                )
                conn.commit()
                print(
                    f"[SEEDED] {item['rule_ref']} v1 -> v2 with AI summary "
                    f"(provider={provider}, quote_verified={result['quote_verified']})"
                )


if __name__ == "__main__":
    seed()
