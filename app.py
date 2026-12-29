import html
import os
from typing import Any, Dict, List, Optional

import psycopg2
from psycopg2.extras import Json, RealDictCursor
import streamlit as st

def _get_database_url() -> str:
    env_url = os.getenv("DATABASE_URL")
    if env_url and env_url.strip():
        return env_url.strip()
    try:
        secret_url = st.secrets.get("DATABASE_URL")
        if secret_url and str(secret_url).strip():
            return str(secret_url).strip()
    except Exception:
        pass
    return "postgresql://postgres:postgres@localhost:5432/fca_poc"

STATUS_LABELS: Dict[str, str] = {
    "pending_review": "Pending Review",
    "in_progress": "In Progress",
    "reviewed_no_action": "Reviewed (No Action)",
    "action_required": "Action Required",
    "resolved": "Resolved",
}

REVIEW_DECISION_OPTIONS = [
    "reviewed_no_action",
    "action_required",
    "in_progress",
    "resolved",
]


def get_connection():
    return psycopg2.connect(_get_database_url())


def fetch_rule_changes(
    status_filter: Optional[str] = None,
) -> List[Dict[str, Any]]:
    query = """
        SELECT
            rc.id::text AS id,
            rc.rule_ref,
            curr.module_code,
            prev.version_number AS previous_version,
            curr.version_number AS current_version,
            prev.raw_text AS previous_text,
            curr.raw_text AS current_text,
            curr.content_hash AS current_hash,
            curr.effective_from,
            rc.diff_text,
            rc.ai_summary,
            rc.ai_model_version,
            rc.status::text AS status,
            rc.reviewed_by,
            rc.reviewed_at,
            rc.detected_at,
            ae_ai.metadata AS ai_event_metadata
        FROM rule_changes rc
        JOIN fca_rule_snapshots curr ON curr.id = rc.current_snapshot_id
        LEFT JOIN fca_rule_snapshots prev ON prev.id = rc.previous_snapshot_id
        LEFT JOIN LATERAL (
            SELECT metadata
            FROM audit_events
            WHERE rule_change_id = rc.id
              AND event_type = 'AI_SUMMARY_GENERATED'
            ORDER BY occurred_at DESC, id DESC
            LIMIT 1
        ) ae_ai ON TRUE
    """
    params: List[Any] = []
    if status_filter and status_filter != "ALL":
        query += " WHERE rc.status = %s::review_status"
        params.append(status_filter)

    query += " ORDER BY rc.detected_at DESC"

    conn = get_connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(query, params)
            return list(cur.fetchall())
    finally:
        conn.close()


def fetch_impacted_controls(rule_ref: str) -> List[Dict[str, Any]]:
    conn = get_connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT
                    ic.control_code,
                    ic.title,
                    ic.owner_team,
                    rcm.rationale
                FROM rule_control_mappings rcm
                JOIN internal_controls ic ON ic.id = rcm.control_id
                WHERE rcm.rule_ref = %s
                ORDER BY ic.control_code
                """,
                (rule_ref,),
            )
            return list(cur.fetchall())
    finally:
        conn.close()


def fetch_audit_events(
    rule_change_id: str, rule_ref: str, current_version: int
) -> List[Dict[str, Any]]:
    conn = get_connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT
                    id,
                    event_type::text AS event_type,
                    actor,
                    metadata,
                    occurred_at
                FROM audit_events
                WHERE rule_change_id = %s
                   OR (
                       rule_change_id IS NULL
                       AND event_type = 'RULE_INGESTED'
                       AND rule_ref = %s
                       AND metadata->>'version' = %s
                   )
                ORDER BY occurred_at ASC, id ASC
                """,
                (rule_change_id, rule_ref, str(current_version)),
            )
            return list(cur.fetchall())
    finally:
        conn.close()


def record_compliance_review(
    rule_change_id: str,
    rule_ref: str,
    actor: str,
    previous_status: str,
    new_status: str,
    comment: str,
    control_codes: List[str],
) -> None:
    conn = get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE rule_changes
                    SET status = %s::review_status,
                        reviewed_by = %s,
                        reviewed_at = NOW()
                    WHERE id = %s
                    """,
                    (new_status, actor, rule_change_id),
                )
                cur.execute(
                    """
                    INSERT INTO audit_events (
                        event_type, rule_ref, rule_change_id, actor, metadata
                    )
                    VALUES ('COMPLIANCE_REVIEWED', %s, %s, %s, %s)
                    """,
                    (
                        rule_ref,
                        rule_change_id,
                        actor,
                        Json(
                            {
                                "previous_status": previous_status,
                                "new_status": new_status,
                                "comment": comment.strip(),
                                "impacted_control_codes": control_codes,
                            }
                        ),
                    ),
                )
    finally:
        conn.close()


def render_colored_diff(diff_text: str) -> str:
    rendered_lines: List[str] = []
    for line in diff_text.splitlines():
        escaped = html.escape(line) or " "
        if line.startswith("+") and not line.startswith("+++"):
            style = "background-color: rgba(46, 160, 67, 0.18); color: inherit;"
        elif line.startswith("-") and not line.startswith("---"):
            style = "background-color: rgba(248, 81, 73, 0.18); color: inherit;"
        elif line.startswith("@@"):
            style = "background-color: rgba(56, 139, 253, 0.15); font-weight: 600;"
        elif line.startswith("---") or line.startswith("+++"):
            style = "opacity: 0.7; font-weight: 600;"
        else:
            style = "background-color: transparent;"

        rendered_lines.append(
            f'<div style="{style} padding: 1px 8px; white-space: pre-wrap;">{escaped}</div>'
        )

    inner_html = "\n".join(rendered_lines)
    return (
        '<div style="font-family: ui-monospace, SFMono-Regular, Menlo, monospace; '
        'font-size: 0.85rem; line-height: 1.5; border: 1px solid rgba(128,128,128,0.3); '
        'border-radius: 6px; padding: 8px 0; overflow-x: auto;">'
        f"{inner_html}</div>"
    )


def format_timestamp(value: Any) -> str:
    if value is None:
        return "-"
    return value.strftime("%Y-%m-%d %H:%M:%S UTC")


st.set_page_config(
    page_title="FCA Handbook API – Compliance Diff & Audit Demo",
    layout="wide",
)

st.title("FCA Handbook API — Compliance Diff & Audit Trail")
st.caption(
    "Immutable snapshot archive, rule-to-control traceability, grounded AI summary "
    "with deterministic quote verification, and append-only audit trail. "
    "(Public sandbox demo — no authentication enabled.)"
)

try:
    all_changes = fetch_rule_changes()
except Exception as exc:
    st.error(f"Could not connect to PostgreSQL: {exc}")
    st.stop()

if not all_changes:
    st.info(
        "No entries in `rule_changes` yet. Run `python seed_demo.py` to populate sample "
        "v1 -> v2 transitions."
    )
    st.stop()

with st.sidebar:
    st.header("Filters")
    pending_count = sum(1 for c in all_changes if c["status"] == "pending_review")
    col_m1, col_m2 = st.columns(2)
    col_m1.metric("Total", len(all_changes))
    col_m2.metric("Pending", pending_count)

    filter_choice = st.selectbox(
        "Status",
        options=["ALL"] + list(STATUS_LABELS.keys()),
        format_func=lambda k: "All" if k == "ALL" else STATUS_LABELS[k],
    )

    filtered_changes = [
        c for c in all_changes if filter_choice == "ALL" or c["status"] == filter_choice
    ]

    if not filtered_changes:
        st.warning("No rule changes match the selected filter.")
        st.stop()

    selected_id = st.radio(
        "Detected Changes",
        options=[c["id"] for c in filtered_changes],
        format_func=lambda cid: next(
            (
                f"{c['rule_ref']} (v{c['previous_version'] or '?'} → v{c['current_version']}) "
                f"— {STATUS_LABELS.get(c['status'], c['status'])}"
                for c in filtered_changes
                if c["id"] == cid
            ),
            cid,
        ),
    )

selected = next(c for c in filtered_changes if c["id"] == selected_id)
impacted_controls = fetch_impacted_controls(selected["rule_ref"])
audit_events = fetch_audit_events(
    selected["id"], selected["rule_ref"], selected["current_version"]
)

prev_ver_label = f"v{selected['previous_version']}" if selected["previous_version"] else "None"
st.subheader(f"{selected['rule_ref']} ({selected['module_code']})")

meta_c1, meta_c2, meta_c3, meta_c4 = st.columns(4)
meta_c1.metric("Version Transition", f"{prev_ver_label} → v{selected['current_version']}")
meta_c2.metric("Status", STATUS_LABELS.get(selected["status"], selected["status"]))
meta_c3.metric("Detected At", format_timestamp(selected["detected_at"]))
meta_c4.metric("Impacted Controls", len(impacted_controls))

if selected["reviewed_by"]:
    st.caption(
        f"Last reviewed by **{selected['reviewed_by']}** "
        f"({format_timestamp(selected['reviewed_at'])}) | "
        f"Current SHA-256: `{selected['current_hash'][:16]}...`"
    )
else:
    st.caption(f"Current SHA-256: `{selected['current_hash'][:16]}...`")

st.markdown("### 1. Rule Comparison (Previous vs. Current)")
tab_diff, tab_side_by_side = st.tabs(["Unified Diff", "Side-by-Side Text"])

with tab_diff:
    st.markdown(render_colored_diff(selected["diff_text"]), unsafe_allow_html=True)

with tab_side_by_side:
    col_old, col_new = st.columns(2)
    with col_old:
        st.markdown(f"**Previous ({prev_ver_label})**")
        st.code(selected["previous_text"] or "(No previous version)", language=None)
    with col_new:
        st.markdown(f"**Current (v{selected['current_version']})**")
        st.code(selected["current_text"], language=None)

left_col, right_col = st.columns([3, 2])

with left_col:
    st.markdown("### 2. Grounded AI Summary")
    ai_summary = selected["ai_summary"]
    ai_meta = selected["ai_event_metadata"] or {}

    if ai_summary:
        quote_verified = ai_meta.get("quote_verified")
        if quote_verified is True:
            st.success(
                "quote_verified: true — Exact quote matched verbatim inside added diff lines."
            )
        elif quote_verified is False:
            st.error(
                "quote_verified: false — Quote could not be verified in diff; manual check required."
            )
        else:
            st.info(
                "quote_verified: null — No new quote to verify in this diff."
            )

        st.markdown(f"**Change Type:** `{ai_summary.get('change_type', '-')}`")
        st.markdown(f"**Summary:** {ai_summary.get('plain_english_summary', '-')}")
        st.markdown("**Exact Quote Added (`exact_quote_added`):**")
        exact_quote = ai_summary.get("exact_quote_added")
        if exact_quote:
            st.code(exact_quote, language=None)
        else:
            st.caption("No new text added.")
        st.markdown(f"**Suggested Action:** {ai_summary.get('suggested_action', '-')}")
        st.caption(
            f"Model: `{selected['ai_model_version'] or ai_meta.get('model_version', '-')}` | "
            f"Prompt: `{ai_meta.get('prompt_version', '-')}` | "
            f"Provider: `{ai_meta.get('provider', '-')}`"
        )
    else:
        st.warning("No AI summary recorded yet (`ai_summary` is NULL).")

with right_col:
    st.markdown("### 3. Impacted Internal Controls")
    if impacted_controls:
        for ctrl in impacted_controls:
            with st.container(border=True):
                st.markdown(f"**{ctrl['control_code']}** — {ctrl['title']}")
                st.caption(f"Owner Team: {ctrl['owner_team']}")
                if ctrl["rationale"]:
                    st.write(ctrl["rationale"])
    else:
        st.info("No internal controls mapped to this FCA rule reference.")

st.markdown("### 4. Human-in-the-Loop Sign-off")
with st.form(key=f"review_form_{selected['id']}"):
    f_col1, f_col2 = st.columns(2)
    with f_col1:
        reviewer_email = st.text_input(
            "Reviewer (Actor / Email)",
            value=selected["reviewed_by"] or "",
            placeholder="compliance.officer@company.co.uk",
        )
    with f_col2:
        default_status = (
            selected["status"]
            if selected["status"] in REVIEW_DECISION_OPTIONS
            else "reviewed_no_action"
        )
        new_status = st.selectbox(
            "Decision",
            options=REVIEW_DECISION_OPTIONS,
            index=REVIEW_DECISION_OPTIONS.index(default_status),
            format_func=lambda k: STATUS_LABELS[k],
        )

    review_note = st.text_area(
        "Review Note (stored in audit_events.metadata)",
        placeholder="e.g. POL-102 checklist updated and sent to Marketing Compliance.",
        height=80,
    )

    submitted = st.form_submit_button("Approve & Record COMPLIANCE_REVIEWED")

    if submitted:
        if not reviewer_email.strip():
            st.error("Please enter the reviewer email or identifier.")
        else:
            try:
                record_compliance_review(
                    rule_change_id=selected["id"],
                    rule_ref=selected["rule_ref"],
                    actor=reviewer_email.strip(),
                    previous_status=selected["status"],
                    new_status=new_status,
                    comment=review_note,
                    control_codes=[c["control_code"] for c in impacted_controls],
                )
                st.rerun()
            except Exception as exc:
                st.error(f"Failed to record audit event: {exc}")

st.markdown("### 5. Append-Only Audit Trail")
if audit_events:
    for event in audit_events:
        header = (
            f"#{event['id']} | **{event['event_type']}** | "
            f"{event['actor']} | {format_timestamp(event['occurred_at'])}"
        )
        with st.expander(header, expanded=(event["event_type"] == "COMPLIANCE_REVIEWED")):
            st.json(event["metadata"])
else:
    st.caption("No audit events found for this record.")
