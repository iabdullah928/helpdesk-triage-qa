from .rulebook import DRIVERS, EFFORT_RUBRIC, RULES, TOPICS, URGENCY

JUDGED_RULES = [r for r in RULES if not r["computed"]]

SYSTEM = f"""\
You are a senior support QA analyst. You read a full support ticket and assess it.

{EFFORT_RUBRIC}
QA rulebook (judge each rule; use passed=null only when the rule truly does not apply):
""" + "\n".join(f"- {r['id']}: {r['text']}" for r in JUDGED_RULES) + """

Be strict and consistent: the same ticket must always get the same score.
Base every judgement on quotes from the ticket. Always answer by calling the record_assessment tool, never in plain text.
"""

TOOL = {
    "name": "record_assessment",
    "description": "Record the triage + QA assessment for one ticket.",
    "input_schema": {
        "type": "object",
        "properties": {
            "topic": {"type": "string", "enum": TOPICS},
            "urgency": {"type": "string", "enum": URGENCY},
            "effort_score": {"type": "integer", "minimum": 1, "maximum": 5},
            "effort_reason": {"type": "string", "description": "One or two sentences, from the customer's point of view"},
            "effort_drivers": {"type": "array", "items": {"type": "string", "enum": DRIVERS}},
            "rules": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "rule_id": {"type": "string", "enum": [r["id"] for r in JUDGED_RULES]},
                        "passed": {"type": ["boolean", "null"]},
                        "evidence": {"type": "string", "description": "Short quote or reason"},
                    },
                    "required": ["rule_id", "passed", "evidence"],
                },
            },
        },
        "required": ["topic", "urgency", "effort_score", "effort_reason", "effort_drivers", "rules"],
    },
}


def user_message(transcript: str, facts: dict) -> str:
    return (
        "Facts computed from the ticket timestamps (trust these over your own arithmetic):\n"
        + "\n".join(f"- {k}: {v}" for k, v in facts.items())
        + "\n\nTICKET:\n" + transcript
    )
