import os
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field

PROMPT_VERSION = "v1.0"

ChangeType = Literal[
    "material_obligation_update",
    "new_requirement",
    "requirement_removed",
    "risk_warning_update",
    "minor_editorial_clarification",
    "other",
]

# Shared strict schema for OpenAI json_schema and Anthropic tool input_schema
SUMMARY_JSON_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "change_type": {
            "type": "string",
            "enum": [
                "material_obligation_update",
                "new_requirement",
                "requirement_removed",
                "risk_warning_update",
                "minor_editorial_clarification",
                "other",
            ],
        },
        "plain_english_summary": {"type": "string"},
        "exact_quote_added": {"type": ["string", "null"]},
        "suggested_action": {"type": "string"},
    },
    "required": [
        "change_type",
        "plain_english_summary",
        "exact_quote_added",
        "suggested_action",
    ],
    "additionalProperties": False,
}

SYSTEM_PROMPT = (
    "You are a UK financial services regulatory compliance analyst. "
    "Analyse the provided FCA Handbook unified diff strictly based on the text given. "
    "Rules:\n"
    "1. Do not invent obligations that are not present in the diff.\n"
    "2. exact_quote_added must be a verbatim substring copied from added (+) lines, "
    "or null if no new text was added.\n"
    "3. If impacted internal controls are listed, reference their control_code "
    "in suggested_action.\n"
    "4. Keep plain_english_summary concise (2-3 sentences max) for compliance reviewers."
)


class RuleChangeSummary(BaseModel):
    change_type: ChangeType
    plain_english_summary: str = Field(min_length=1)
    exact_quote_added: Optional[str] = None
    suggested_action: str = Field(min_length=1)


def _normalize_whitespace(text: str) -> str:
    return " ".join(text.strip().split())


def verify_exact_quote_in_diff(
    diff_text: str, exact_quote: Optional[str]
) -> Optional[bool]:
    """
    Deterministic hallucination guard: checks whether `exact_quote` appears verbatim
    (whitespace-normalized) inside the added (+) lines of the unified diff.
    """
    if not exact_quote or not exact_quote.strip():
        return None

    added_lines = [
        line[1:]
        for line in diff_text.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]
    normalized_added = _normalize_whitespace(" ".join(added_lines))
    normalized_quote = _normalize_whitespace(exact_quote)
    return normalized_quote in normalized_added


def _build_user_prompt(
    rule_ref: str,
    diff_text: str,
    impacted_controls: Optional[List[Dict[str, Any]]] = None,
) -> str:
    controls_block = "None mapped."
    if impacted_controls:
        controls_block = "\n".join(
            f"- {c['control_code']} (Owner: {c['owner_team']})"
            for c in impacted_controls
        )

    return (
        f"FCA Rule Reference: {rule_ref}\n\n"
        f"Impacted Internal Controls:\n{controls_block}\n\n"
        f"Unified Diff:\n```diff\n{diff_text}\n```"
    )


def _call_mock(
    rule_ref: str,
    diff_text: str,
    impacted_controls: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[RuleChangeSummary, str, Dict[str, Any]]:
    """Zero-cost local summariser for demos and CI without external LLM API keys."""
    added_lines = [
        line[1:].strip()
        for line in diff_text.splitlines()
        if line.startswith("+") and not line.startswith("+++") and line[1:].strip()
    ]
    removed_lines = [
        line[1:].strip()
        for line in diff_text.splitlines()
        if line.startswith("-") and not line.startswith("---") and line[1:].strip()
    ]

    exact_quote: Optional[str] = added_lines[0] if added_lines else None
    added_joined = " ".join(added_lines).lower()

    if "risk warning" in added_joined:
        change_type: ChangeType = "risk_warning_update"
    elif added_lines and removed_lines:
        change_type = "material_obligation_update"
    elif added_lines:
        change_type = "new_requirement"
    elif removed_lines:
        change_type = "requirement_removed"
    else:
        change_type = "minor_editorial_clarification"

    if impacted_controls:
        codes = ", ".join(c["control_code"] for c in impacted_controls)
        teams = ", ".join(sorted({c["owner_team"] for c in impacted_controls}))
        action = f"Review and update internal control(s) {codes} with {teams}."
    else:
        action = f"Review {rule_ref} change and confirm whether a new internal control mapping is required."

    summary_text = (
        f"[Mock Summary] Detected a {change_type.replace('_', ' ')} in {rule_ref}. "
        "Please compare the side-by-side text and exact quote before signing off."
    )

    summary = RuleChangeSummary(
        change_type=change_type,
        plain_english_summary=summary_text,
        exact_quote_added=exact_quote,
        suggested_action=action,
    )
    return summary, "mock-local-v1", {"prompt_tokens": 0, "completion_tokens": 0}


def _call_openai(
    user_prompt: str, model: str
) -> Tuple[RuleChangeSummary, str, Dict[str, Any]]:
    from openai import OpenAI

    client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
    response = client.chat.completions.create(
        model=model,
        temperature=0,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        response_format={
            "type": "json_schema",
            "json_schema": {
                "name": "fca_rule_change_summary",
                "strict": True,
                "schema": SUMMARY_JSON_SCHEMA,
            },
        },
    )

    raw_content = response.choices[0].message.content
    if not raw_content:
        raise ValueError("OpenAI returned an empty response (possible refusal or truncation).")

    summary = RuleChangeSummary.model_validate_json(raw_content)
    usage = {}
    if response.usage:
        usage = {
            "prompt_tokens": response.usage.prompt_tokens,
            "completion_tokens": response.usage.completion_tokens,
        }
    return summary, response.model, usage


def _call_anthropic(
    user_prompt: str, model: str
) -> Tuple[RuleChangeSummary, str, Dict[str, Any]]:
    from anthropic import Anthropic

    client = Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
    response = client.messages.create(
        model=model,
        max_tokens=1024,
        temperature=0,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_prompt}],
        tools=[
            {
                "name": "record_rule_change_summary",
                "description": "Record a grounded structured summary of an FCA rule diff.",
                "input_schema": SUMMARY_JSON_SCHEMA,
            }
        ],
        tool_choice={"type": "tool", "name": "record_rule_change_summary"},
    )

    tool_block = next(
        (
            block
            for block in response.content
            if block.type == "tool_use" and block.name == "record_rule_change_summary"
        ),
        None,
    )
    if not tool_block:
        raise ValueError("Anthropic response did not contain the expected tool_use block.")

    summary = RuleChangeSummary.model_validate(tool_block.input)
    usage = {
        "input_tokens": response.usage.input_tokens,
        "output_tokens": response.usage.output_tokens,
    }
    return summary, response.model, usage


def summarise_and_record_change(
    conn,
    rule_change_id: str,
    rule_ref: str,
    diff_text: str,
    impacted_controls: Optional[List[Dict[str, Any]]] = None,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    actor: str = "ai:summariser",
) -> Dict[str, Any]:
    """
    Generates a structured JSON summary for `diff_text`, deterministically verifies
    `exact_quote_added`, updates `rule_changes`, and appends an `AI_SUMMARY_GENERATED` audit event.
    """
    selected_provider = (provider or os.getenv("LLM_PROVIDER", "mock")).lower()
    user_prompt = _build_user_prompt(rule_ref, diff_text, impacted_controls)

    if selected_provider == "mock":
        summary, resolved_model, usage = _call_mock(
            rule_ref, diff_text, impacted_controls
        )
    elif selected_provider in ("openai", "anthropic"):
        selected_model = model or os.getenv("LLM_MODEL")
        if not selected_model:
            raise ValueError(
                "LLM_MODEL environment variable or model argument is required "
                f"when using provider='{selected_provider}'."
            )
        if selected_provider == "openai":
            summary, resolved_model, usage = _call_openai(user_prompt, selected_model)
        else:
            summary, resolved_model, usage = _call_anthropic(user_prompt, selected_model)
    else:
        raise ValueError(
            f"Unsupported provider '{selected_provider}'. Use 'mock', 'openai', or 'anthropic'."
        )

    quote_verified = verify_exact_quote_in_diff(diff_text, summary.exact_quote_added)
    summary_payload = summary.model_dump()

    from psycopg2.extras import Json

    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE rule_changes
            SET ai_summary = %s,
                ai_model_version = %s
            WHERE id = %s
            """,
            (Json(summary_payload), resolved_model, rule_change_id),
        )

        cur.execute(
            """
            INSERT INTO audit_events (
                event_type, rule_ref, rule_change_id, actor, metadata
            )
            VALUES ('AI_SUMMARY_GENERATED', %s, %s, %s, %s)
            """,
            (
                rule_ref,
                rule_change_id,
                actor,
                Json(
                    {
                        "provider": selected_provider,
                        "model_version": resolved_model,
                        "prompt_version": PROMPT_VERSION,
                        "change_type": summary.change_type,
                        "quote_verified": quote_verified,
                        "usage": usage,
                    }
                ),
            ),
        )

    return {
        "rule_change_id": rule_change_id,
        "model_version": resolved_model,
        "quote_verified": quote_verified,
        "summary": summary_payload,
    }
