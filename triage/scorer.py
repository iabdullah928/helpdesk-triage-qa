"""Score one ticket: Claude (or the offline mock) + computed rules."""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass

from .facts import ticket_facts, transcript
from .prompts import JUDGED_RULES, SYSTEM, TOOL, user_message
from .rulebook import RULE_IDS, SLA_HOURS


@dataclass
class Settings:
    api_key: str = ""
    model: str = "claude-sonnet-5-6"
    input_usd_per_mtok: float = 3.0
    output_usd_per_mtok: float = 15.0

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            api_key=os.getenv("ANTHROPIC_API_KEY", ""),
            model=os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-6"),
            input_usd_per_mtok=float(os.getenv("CLAUDE_INPUT_USD_PER_MTOK", 3)),
            output_usd_per_mtok=float(os.getenv("CLAUDE_OUTPUT_USD_PER_MTOK", 15)),
        )

    @property
    def mode(self) -> str:
        forced = os.getenv("LLM_MODE", "").lower()
        return forced if forced in {"mock", "claude"} else ("claude" if self.api_key else "mock")


class Scorer:
    def __init__(self, settings: Settings | None = None, client=None):
        self.s = settings or Settings.from_env()
        self.mode = self.s.mode
        self._client = client
        if self._client is None and self.mode == "claude":
            from .claude_http import ClaudeHTTP  # plain httpx: no compiled dependencies

            self._client = ClaudeHTTP(api_key=self.s.api_key)

    async def score(self, ticket: dict) -> dict:
        facts = ticket_facts(ticket)
        t0 = time.perf_counter()
        if self.mode == "mock":
            out, inp, outp = mock_assess(ticket, facts), 0, 0
        else:
            # Some models don't allow forcing a tool, so ask for it and retry once if it's missing.
            messages = [{"role": "user", "content": user_message(transcript(ticket), facts)}]
            inp = outp = 0
            block = None
            for _ in range(2):
                resp = await self._client.messages.create(
                    model=self.s.model, max_tokens=3000, system=SYSTEM, tools=[TOOL],
                    tool_choice={"type": "auto"}, messages=messages,
                )
                inp += resp.usage.input_tokens
                outp += resp.usage.output_tokens
                block = next((b for b in resp.content if b.type == "tool_use" and b.name == "record_assessment"), None)
                if block is not None:
                    break
                messages += [{"role": "assistant", "content": resp.content},
                             {"role": "user", "content": "Please record your assessment by calling the record_assessment tool now."}]
            if block is None:
                raise RuntimeError(f"ticket {ticket['id']}: model did not return an assessment")
            out = dict(block.input)

        rules = {r["rule_id"]: {"passed": r.get("passed"), "evidence": r.get("evidence", "")} for r in out.get("rules", [])}
        rules["R4_first_response_sla"] = {
            "passed": facts["sla_met"] if facts["first_response_hours"] is not None else None,
            "evidence": f"first reply after {facts['first_response_hours']} h (target {SLA_HOURS} h)",
        }
        for rid in RULE_IDS:  # every rule present, in rulebook order
            rules.setdefault(rid, {"passed": None, "evidence": "not assessed"})
        cost = 0.0 if self.mode == "mock" else inp / 1e6 * self.s.input_usd_per_mtok + outp / 1e6 * self.s.output_usd_per_mtok
        return {
            "ticket_id": ticket["id"],
            "assignee": ticket.get("assignee", ""),
            "created_at": ticket.get("created_at", ""),
            "topic": out["topic"],
            "urgency": out["urgency"],
            "effort_score": int(out["effort_score"]),
            "effort_reason": out["effort_reason"],
            "effort_drivers": out.get("effort_drivers", []),
            "rules": {rid: rules[rid] for rid in RULE_IDS},
            "facts": facts,
            "mode": self.mode,
            "model": self.s.model if self.mode == "claude" else "offline-mock",
            "input_tokens": inp,
            "output_tokens": outp,
            "cost_usd": round(cost, 6),
            "latency_ms": int((time.perf_counter() - t0) * 1000),
        }


# ---------------------------------------------------------------- offline mock
TOPIC_WORDS = {
    "refund": r"refund|returned", "billing": r"charged|charge|payment", "account": r"log ?in|password|locked|account",
    "defect": r"leak|broken|cracked|stopped|damaged|faulty", "shipping": r"arriv|tracking|deliver|courier|parcel",
    "howto": r"how do i|how to|discount|warranty|change the",
}
REPEAT = re.compile(r"already|again|twice|first message|third time|fourth time", re.I)


def mock_assess(ticket: dict, facts: dict) -> dict:
    """Transparent keyword/count rules so the repo runs with no API key. Not a substitute for the model."""
    msgs = ticket["messages"]
    text = " ".join(m["body"] for m in msgs)
    cust_text = " ".join(m["body"] for m in msgs if m["author"] == "customer")
    first_text = msgs[0]["body"].lower()
    topic = next((t for t, p in TOPIC_WORDS.items() if re.search(p, first_text)), "other")
    repeated = bool(REPEAT.search(cust_text))
    transfer = len(facts["agents_involved"]) > 1
    unresolved = facts["status"] != "solved"
    effort = 1 + (facts["agent_replies"] >= 2) + repeated + transfer + (unresolved or bool(re.search(r"third time|fourth", cust_text, re.I)))
    effort = max(1, min(5, effort))
    drivers = [d for d, on in [("clarification", facts["agent_replies"] >= 2 and not repeated), ("repeated_info", repeated),
                               ("transfer", transfer), ("multiple_contacts", facts["customer_messages"] >= 3),
                               ("long_wait", (facts["longest_customer_wait_hours"] or 0) > 24), ("unresolved", unresolved)] if on]
    urgency = "urgent" if re.search(r"disput|review|dangerous", cust_text, re.I) else ("high" if effort >= 4 else "normal")

    agents = [m for m in msgs if m["author"] == "agent"]
    first_name = ticket.get("requester", {}).get("name", " ").split()[0]
    first_agent = agents[0]["body"] if agents else ""
    last_agent = agents[-1]["body"] if agents else ""
    vague = any(re.search(r"be in touch|pass this to", a["body"], re.I) for a in agents)
    rules = [
        {"rule_id": "R1_greeting", "passed": first_agent.startswith(f"Hi {first_name}"), "evidence": first_agent.split("\n")[0][:80]},
        {"rule_id": "R2_empathy", "passed": bool(re.search(r"sorry|apolog|understand", first_agent, re.I)), "evidence": "[mock] keyword check"},
        {"rule_id": "R3_no_repeat_ask", "passed": not repeated, "evidence": "[mock] customer says they already gave it" if repeated else "[mock] none"},
        {"rule_id": "R5_clear_next_step", "passed": not vague, "evidence": "[mock] vague handoff" if vague else "[mock] concrete"},
        {"rule_id": "R6_closing", "passed": bool(re.search(r"anything else", last_agent, re.I)), "evidence": "[mock] keyword check"},
        {"rule_id": "R7_warm_handoff", "passed": (not repeated) if transfer else None, "evidence": "[mock] handoff check" if transfer else "no handoff"},
    ]
    reason = f"[mock] {facts['customer_messages']} customer messages, {facts['agent_replies']} agent replies" + (
        ", had to repeat information" if repeated else "") + (", passed between agents" if transfer else "") + (", still unresolved" if unresolved else "") + "."
    return {"topic": topic, "urgency": urgency, "effort_score": effort, "effort_reason": reason, "effort_drivers": drivers, "rules": rules}
