"""Facts computed in code from the ticket history, so the model never does date math."""

from __future__ import annotations

from datetime import datetime

from .rulebook import SLA_HOURS


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s)


def ticket_facts(ticket: dict) -> dict:
    msgs = ticket["messages"]
    cust = [m for m in msgs if m["author"] == "customer"]
    agents = [m for m in msgs if m["author"] == "agent"]
    first_cust = _t(cust[0]["at"]) if cust else None
    first_agent = _t(agents[0]["at"]) if agents else None
    frh = round((first_agent - first_cust).total_seconds() / 3600, 1) if first_cust and first_agent else None

    # longest time the customer waited for an agent reply
    waits, pending = [], None
    for m in msgs:
        if m["author"] == "customer" and pending is None:
            pending = _t(m["at"])
        elif m["author"] == "agent" and pending is not None:
            waits.append((_t(m["at"]) - pending).total_seconds() / 3600)
            pending = None
    last = _t(msgs[-1]["at"])
    if pending is not None:  # customer still waiting
        waits.append((last - pending).total_seconds() / 3600)

    return {
        "customer_messages": len(cust),
        "agent_replies": len(agents),
        "agents_involved": sorted({m["name"] for m in agents}),
        "first_response_hours": frh,
        "longest_customer_wait_hours": round(max(waits), 1) if waits else None,
        "open_hours": round((last - first_cust).total_seconds() / 3600, 1) if first_cust else 0,
        "status": ticket.get("status", ""),
        "sla_met": frh is not None and frh <= SLA_HOURS,
    }


def transcript(ticket: dict) -> str:
    lines = [f"Ticket #{ticket['id']} · subject: {ticket['subject']} · channel: {ticket.get('channel', '')} · status: {ticket.get('status', '')}"]
    for m in ticket["messages"]:
        who = "CUSTOMER" if m["author"] == "customer" else f"AGENT ({m['name']})"
        lines.append(f"\n[{m['at']}] {who}:\n{m['body']}")
    return "\n".join(lines)
