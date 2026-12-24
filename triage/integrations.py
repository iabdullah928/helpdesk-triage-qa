"""Slack alerts and Zendesk (pull tickets, write the score back).

Zendesk setup (14-day free trial works). Two ways to authenticate:

  OAuth (new accounts: Zendesk no longer lets them create API tokens)
    Admin Center > Apps and integrations > APIs > OAuth clients > Add OAuth client
    (client kind: Confidential). Copy the secret shown after saving.
    .env: ZENDESK_OAUTH_CLIENT_ID (the client's identifier), ZENDESK_OAUTH_CLIENT_SECRET

  API token (older accounts; Zendesk retires these on 2027-04-30)
    Admin Center > Apps and integrations > APIs > API tokens.
    .env: ZENDESK_EMAIL, ZENDESK_API_TOKEN

  Both: Admin Center > Objects and rules > Ticket fields > add a Number field
  "Customer effort"; put its id in ZENDESK_EFFORT_FIELD_ID, plus ZENDESK_SUBDOMAIN.
"""

from __future__ import annotations

import html
import os
import time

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
                 effort_field_id: str | None = None, transport: httpx.BaseTransport | None = None,
                 client_id: str | None = None, client_secret: str | None = None):
        self.subdomain = subdomain or os.getenv("ZENDESK_SUBDOMAIN", "")
        email = email or os.getenv("ZENDESK_EMAIL", "")
        token = token or os.getenv("ZENDESK_API_TOKEN", "")
        client_id = client_id or os.getenv("ZENDESK_OAUTH_CLIENT_ID", "")
        client_secret = client_secret or os.getenv("ZENDESK_OAUTH_CLIENT_SECRET", "")
        self.effort_field_id = effort_field_id or os.getenv("ZENDESK_EFFORT_FIELD_ID", "")
        if not self.subdomain:
            raise IntegrationError("Set ZENDESK_SUBDOMAIN")
        base = f"https://{self.subdomain}.zendesk.com"
        if client_id and client_secret:
            access = self._oauth_token(base, client_id, client_secret, transport)
            self.http = httpx.Client(base_url=f"{base}/api/v2", headers={"Authorization": f"Bearer {access}"},
                                     timeout=30, transport=transport)
            self.auth_mode = "oauth"
        elif email and token:
            self.http = httpx.Client(base_url=f"{base}/api/v2", auth=(f"{email}/token", token), timeout=30, transport=transport)
            self.auth_mode = "api_token"
        else:
            raise IntegrationError("Set ZENDESK_OAUTH_CLIENT_ID + ZENDESK_OAUTH_CLIENT_SECRET (or ZENDESK_EMAIL + ZENDESK_API_TOKEN)")

    @staticmethod
    def _oauth_token(base: str, client_id: str, client_secret: str, transport) -> str:
        """Client-credentials grant: exchange the confidential client's secret for an access token."""
        with httpx.Client(timeout=30, transport=transport) as c:
            res = c.post(f"{base}/oauth/tokens", json={
                "grant_type": "client_credentials", "client_id": client_id,
                "client_secret": client_secret, "scope": "read write",
            })
        if res.status_code >= 400:
            raise IntegrationError(f"Zendesk OAuth token request failed ({res.status_code}): {res.text[:300]}")
        token = res.json().get("access_token")
        if not token:
            raise IntegrationError("Zendesk OAuth response had no access_token")
        return token

    def _req(self, method: str, path: str, **kw) -> dict:
        # Trial accounts have low rate limits: wait as Zendesk asks (Retry-After) and try again.
        for attempt in range(5):
            res = self.http.request(method, path, **kw)
            if res.status_code != 429:
                break
            wait = min(float(res.headers.get("Retry-After", 10) or 10), 90)
            print(f"  Zendesk rate limit: waiting {wait:.0f}s (attempt {attempt + 1}/5)")
            time.sleep(wait)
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

    def count_sample_tickets(self, query: str = "type:ticket tags:demo_sample") -> int:
        return int(self._req("GET", "/search/count.json", params={"query": query}).get("count", 0))

    # -- pull tickets with their full history
    def fetch_tickets(self, query: str = "type:ticket tags:demo_sample", limit: int = 100) -> list[dict]:
        results = self._req("GET", "/search.json", params={"query": query, "per_page": min(limit, 100)}).get("results", [])
        names: dict[int, str] = {}
        ids = sorted({zt["requester_id"] for zt in results[:limit] if zt.get("requester_id")})
        if ids:
            users = self._req("GET", "/users/show_many.json", params={"ids": ",".join(map(str, ids))}).get("users", [])
            names = {u["id"]: u.get("name", "") for u in users}
        tickets = []
        for zt in results[:limit]:
            comments = self._req("GET", f"/tickets/{zt['id']}/comments.json").get("comments", [])
            msgs = []
            for c in comments:
                if not c.get("public", True):
                    continue  # skip internal notes (including our own write-backs)
                body = html.unescape(c.get("plain_body") or c["body"]).replace(" \n ", "\n\n")
                is_customer = c["author_id"] == zt["requester_id"]
                name = names.get(zt["requester_id"]) or "Customer"
                if not is_customer and body.startswith("[") and "]" in body[:30]:  # sample replies are prefixed with the agent's name
                    name, body = body[1:body.index("]")], body[body.index("]") + 1:].strip()
                elif not is_customer:
                    name = "Agent"
                msgs.append({"author": "customer" if is_customer else "agent", "name": name,
                             "at": c["created_at"].replace("Z", "+00:00"), "body": body})
            agent = next((tag[6:] for tag in zt.get("tags", []) if tag.startswith("agent_")), str(zt.get("assignee_id") or ""))
            tickets.append({"id": zt["id"], "subject": zt["subject"], "channel": zt.get("via", {}).get("channel", ""),
                            "created_at": zt["created_at"].replace("Z", "+00:00"), "status": "solved" if zt["status"] in ("solved", "closed") else "open",
                            "assignee": agent, "requester": {"name": names.get(zt["requester_id"], ""), "email": ""}, "messages": msgs})
        return tickets

    # -- write the score back
    def write_back(self, a: dict) -> dict:
        tags = [f"effort_{a['effort_score']}", f"topic_{a['topic']}"] + (["effort_high"] if a["effort_score"] >= 4 else [])
        ticket: dict = {
            "comment": {"public": False, "body": f"AI effort score: {a['effort_score']}/5. {a['effort_reason']}\nFailed QA rules: "
                        + (", ".join(r for r, v in a["rules"].items() if v["passed"] is False) or "none")},
        }
        if self.effort_field_id:
            ticket["custom_fields"] = [{"id": int(self.effort_field_id), "value": a["effort_score"]}]
        result = self._req("PUT", f"/tickets/{a['ticket_id']}.json", json={"ticket": ticket})
        # Tags API adds tags without touching existing ones (a plain ticket update ignores additional_tags).
        self._req("PUT", f"/tickets/{a['ticket_id']}/tags.json", json={"tags": tags})
        return result
