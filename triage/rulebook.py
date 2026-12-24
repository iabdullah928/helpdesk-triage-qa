"""The company's QA rulebook and the customer-effort rubric.

Edit these to match a client's own support guidelines. Rules marked
`computed` are checked in code (exact, free); the rest are judged by Claude.
"""

RULES = [
    {"id": "R1_greeting", "text": "The agent's first reply greets the customer by their first name.", "computed": False},
    {"id": "R2_empathy", "text": "The agent's first reply acknowledges the problem or apologises where appropriate.", "computed": False},
    {"id": "R3_no_repeat_ask", "text": "No agent asks for information the customer had already provided earlier in the ticket.", "computed": False},
    {"id": "R4_first_response_sla", "text": "The first agent reply arrives within 4 hours of the customer's first message.", "computed": True},
    {"id": "R5_clear_next_step", "text": "Every agent reply gives either a concrete resolution or a specific next step with a timeframe (vague replies like 'they'll be in touch' fail).", "computed": False},
    {"id": "R6_closing", "text": "The final agent reply offers further help.", "computed": False},
    {"id": "R7_warm_handoff", "text": "If the ticket was passed to another agent or team, the new agent continues without making the customer repeat themselves. Not applicable if there was no handoff.", "computed": False},
]
RULE_IDS = [r["id"] for r in RULES]
SLA_HOURS = 4

EFFORT_RUBRIC = """\
Customer effort score (1 = effortless, 5 = very high effort), judged from the CUSTOMER's point of view:
1 - Resolved in the first agent reply; the customer only had to write once.
2 - One extra exchange (e.g. a reasonable clarifying question), then resolved.
3 - The customer had to repeat information OR wait unusually long, but it got resolved.
4 - Several of: repeated information, a handoff/transfer, chasing for updates, long waits; eventually resolved.
5 - Customer chased multiple times, repeated themselves, was bounced between people/channels, and the issue is still unresolved or they are threatening to leave/dispute.
"""

DRIVERS = ["clarification", "repeated_info", "long_wait", "transfer", "multiple_contacts", "channel_switch", "unresolved", "reopened"]
TOPICS = ["shipping", "refund", "billing", "account", "defect", "howto", "other"]
URGENCY = ["low", "normal", "high", "urgent"]
