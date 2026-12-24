"""Slack alerts and Zendesk (pull tickets, write the score back).

Zendesk setup (14-day free trial works):
  Admin Center > Apps and integrations > Zendesk API > enable token access, add a token.
  Admin Center > Objects and rules > Ticket fields > add a Number field "Customer effort"; copy its field id.
  .env: ZENDESK_SUBDOMAIN, ZENDESK_EMAIL, ZENDESK_API_TOKEN, ZENDESK_EFFORT_FIELD_ID
"""

from __future__ import annotations

import os

import httpx


class IntegrationError(Exception):
    pass


# ------------------------------------------------------------------- Slack
def slack_alert(assessment: dict, ticket_url: str = "", transport: httpx.BaseTransport | None = None) -> bool:
    url = os.getenv("SLACK_WEBHOOK_URL", "")
    if not url:
        print(f"[alert] ticket {assessment['ticket_id']} effort {assessment['effort_score']}: {assessment['effort_reason']}")
        return False
    failed = [rid for rid, r in assessment["rules"].items() if r["passed"] is False]
    text = (
        f":warning: *High customer effort ({assessment['effort_score']}/5)* on ticket "
        f"{f'<{ticket_url}|#{assessment['ticket_id']}>' if ticket_url else '#' + str(assessment['ticket_id'])} "
        f"· {assessment['topic']} · {assessment['urgency']} · agent {assessment['assignee'] or '-'}\n"
        f">{assessment['effort_reason']}\n"
        f"Failed QA rules: {', '.join(failed) or 'none'}"
    )
    with httpx.Client(timeout=10, transport=transport) as c:
        res = c.post(url, json={"text": text})
    if res.status_code != 200:
        raise IntegrationError(f"Slack webhook returned {res.status_code}: {res.text[:200]}")
    return True


# ----------------------------------------------------------------- Zendesk
class Zendesk:
    def __init__(self, subdomain: str | None = None, email: str | None = None, token: str | None = None,
                 effort_field_id: str | None = None, transport: httpx.BaseTransport | None = None):
        self.subdomain = subdomain or os.getenv("ZENDESK_SUBDOMAIN", "")
        email = email or os.getenv("ZENDESK_EMAIL", "")
        token = token or os.getenv("ZENDESK_API_TOKEN", "")
        self.effort_field_id = effort_field_id or os.getenv("ZENDESK_EFFORT_FIELD_ID", "")
        if not (self.subdomain and email and token):
            raise IntegrationError("Set ZENDESK_SUBDOMAIN, ZENDESK_EMAIL and ZENDESK_API_TOKEN")
        self.http = httpx.Client(base_url=f"https://{self.subdomain}.zendesk.com/api/v2",
                                 auth=(f"{email}/token", token), timeout=30, transport=transport)

    def _req(self, method: str, path: str, **kw) -> dict:
        res = self.http.request(method, path, **kw)
        if res.status_code == 429:
            raise IntegrationError(f"Zendesk rate limit, retry after {res.headers.get('Retry-After', '?')}s")
        if res.status_code >= 400:
            raise IntegrationError(f"Zendesk {res.status_code}: {res.text[:300]}")
        return res.json() if res.content else {}

    def ticket_url(self, ticket_id: int) -> str:
        return f"https://{self.subdomain}.zendesk.com/agent/tickets/{ticket_id}"

    # -- load sample tickets into a trial account
    def create_sample_ticket(self, t: dict) -> int:
        first, rest = t["messages"][0], t["messages"][1:]
        data = self._req("POST", "/tickets.json", json={"ticket": {
            "subject": t["subject"],
            "comment": {"body": first["body"]},
            "requester": {"name": t["requester"]["name"], "email": t["requester"]["email"]},
            "tags": ["demo_sample", f"agent_{t.get('assignee', '').lower()}"],
        }})
        zid, requester_id = data["ticket"]["id"], data["ticket"]["requester_id"]
        for m in rest:
            comment = {"body": m["body"] if m["author"] == "customer" else f"[{m['name']}] {m['body']}", "public": True}
            if m["author"] == "customer":
                comment["author_id"] = requester_id
            self._req("PUT", f"/tickets/{zid}.json", json={"ticket": {"comment": comment}})
        if t.get("status") == "solved":
            self._req("PUT", f"/tickets/{zid}.json", json={"ticket": {"status": "solved"}})
        return zid

    # -- pull tickets with their full history
    def fetch_tickets(self, query: str = "type:ticket tags:demo_sample", limit: int = 100) -> list[dict]:
        results = self._req("GET", "/search.json", params={"query": query, "per_page": min(limit, 100)}).get("results", [])
        tickets = []
        for zt in results[:limit]:
            comments = self._req("GET", f"/tickets/{zt['id']}/comments.json").get("comments", [])
            msgs = [{"author": "customer" if c["author_id"] == zt["requester_id"] else "agent",
                     "name": "customer" if c["author_id"] == zt["requester_id"] else str(c["author_id"]),
                     "at": c["created_at"].replace("Z", "+00:00"), "body": c.get("plain_body") or c["body"]} for c in comments]
            agent = next((tag[6:] for tag in zt.get("tags", []) if tag.startswith("agent_")), str(zt.get("assignee_id") or ""))
            tickets.append({"id": zt["id"], "subject": zt["subject"], "channel": zt.get("via", {}).get("channel", ""),
                            "created_at": zt["created_at"].replace("Z", "+00:00"), "status": "solved" if zt["status"] in ("solved", "closed") else "open",
                            "assignee": agent, "requester": {"name": "", "email": ""}, "messages": msgs})
        return tickets

    # -- write the score back
    def write_back(self, a: dict) -> dict:
        ticket: dict = {
            "additional_tags": [f"effort_{a['effort_score']}", f"topic_{a['topic']}"] + (["effort_high"] if a["effort_score"] >= 4 else []),
            "comment": {"public": False, "body": f"AI effort score: {a['effort_score']}/5. {a['effort_reason']}\nFailed QA rules: "
                        + (", ".join(r for r, v in a["rules"].items() if v["passed"] is False) or "none")},
        }
        if self.effort_field_id:
            ticket["custom_fields"] = [{"id": int(self.effort_field_id), "value": a["effort_score"]}]
        return self._req("PUT", f"/tickets/{a['ticket_id']}.json", json={"ticket": ticket})
