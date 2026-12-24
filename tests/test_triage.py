import json

import httpx
import pytest

from triage.__main__ import LABELS, load_tickets, score_tickets
from triage.evaluate import evaluate, load_labels, quadratic_weighted_kappa, report_md
from triage.facts import ticket_facts, transcript
from triage.integrations import Zendesk, slack_alert
from triage.rulebook import RULE_IDS
from triage.scorer import Scorer, Settings
from triage.store import Store

TICKETS = load_tickets()
BY_ID = {t["id"]: t for t in TICKETS}


@pytest.fixture(autouse=True)
def mock_mode(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "mock")
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)


def test_sample_data_shape():
    assert len(TICKETS) == 100
    labels = load_labels(LABELS)
    assert len(labels) == 50 and set(labels) <= set(BY_ID)
    assert {l["effort"] for l in labels.values()} == {1, 2, 3, 4, 5}


def test_facts_are_computed_from_timestamps():
    t = {"id": 1, "subject": "x", "status": "solved", "messages": [
        {"author": "customer", "name": "A", "at": "2026-11-01T10:00+00:00", "body": "help"},
        {"author": "agent", "name": "Hina", "at": "2026-11-01T15:30+00:00", "body": "done"},
        {"author": "customer", "name": "A", "at": "2026-11-02T10:00+00:00", "body": "still broken"},
        {"author": "agent", "name": "Omar", "at": "2026-11-03T12:00+00:00", "body": "fixed"},
    ]}
    f = ticket_facts(t)
    assert f["first_response_hours"] == 5.5 and f["sla_met"] is False
    assert f["longest_customer_wait_hours"] == 26.0
    assert f["agents_involved"] == ["Hina", "Omar"] and f["customer_messages"] == 2
    assert "AGENT (Omar)" in transcript(t)


async def test_mock_scorer_output_shape():
    a = await Scorer().score(TICKETS[0])
    assert 1 <= a["effort_score"] <= 5
    assert list(a["rules"]) == RULE_IDS
    assert a["rules"]["R4_first_response_sla"]["evidence"].startswith("first reply after")
    assert a["mode"] == "mock" and a["cost_usd"] == 0


class FakeClaude:
    """Returns real Anthropic SDK objects, as the live API would."""

    def __init__(self, effort=4):
        global Message, ToolUseBlock, Usage
        try:  # optional: on some Windows machines Application Control blocks the SDK's compiled parts
            from anthropic.types import Message, ToolUseBlock, Usage
        except ImportError:
            pytest.skip("anthropic SDK not installed or not loadable")
        self.calls, self.effort = [], effort
        self.messages = self

    async def create(self, **kw):
        self.calls.append(kw)
        return Message(id="m", type="message", role="assistant", model="claude-test", stop_reason="tool_use", stop_sequence=None,
                       usage=Usage(input_tokens=2000, output_tokens=300),
                       content=[ToolUseBlock(type="tool_use", id="t1", name="record_assessment", input={
                           "topic": "refund", "urgency": "high", "effort_score": self.effort,
                           "effort_reason": "Customer repeated the order number after a handoff.",
                           "effort_drivers": ["repeated_info", "transfer"],
                           "rules": [{"rule_id": "R1_greeting", "passed": True, "evidence": "Hi Amna"},
                                     {"rule_id": "R3_no_repeat_ask", "passed": False, "evidence": "asked for order number again"},
                                     {"rule_id": "R7_warm_handoff", "passed": None, "evidence": "no handoff"}]})])


async def test_claude_path_with_sdk_objects(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "claude")
    fake = FakeClaude()
    a = await Scorer(Settings(api_key="x", input_usd_per_mtok=3, output_usd_per_mtok=15), client=fake).score(TICKETS[0])
    call = fake.calls[0]
    assert call["tool_choice"] == {"type": "auto"} and call["tools"][0]["name"] == "record_assessment"
    assert "first_response_hours" in call["messages"][0]["content"]  # facts are given to the model
    assert a["effort_score"] == 4 and a["rules"]["R3_no_repeat_ask"]["passed"] is False
    assert a["rules"]["R2_empathy"]["evidence"] == "not assessed"     # missing rule filled in, not dropped
    assert a["cost_usd"] == pytest.approx((2000 * 3 + 300 * 15) / 1e6)


def test_kappa():
    assert quadratic_weighted_kappa([1, 2, 3, 4, 5], [1, 2, 3, 4, 5]) == 1.0
    assert quadratic_weighted_kappa([1, 2, 3, 4, 5], [5, 4, 3, 2, 1]) < 0
    assert 0.5 < quadratic_weighted_kappa([1, 2, 3, 4, 5, 3], [1, 2, 4, 4, 5, 2]) < 1


def test_evaluate_agreement_and_consistency():
    def row(tid, run, effort):
        return {"ticket_id": tid, "run_no": run, "effort_score": effort, "topic": "refund", "effort_reason": "r",
                "rules": {"R1": {"passed": run == 1}}, "mode": "claude", "model": "m", "cost_usd": 0.01, "latency_ms": 1000}
    rows = [row(1, r, 3) for r in (1, 2, 3)] + [row(2, 1, 3), row(2, 2, 3), row(2, 3, 2)]
    labels = {1: {"effort": 3, "topic": "refund"}, 2: {"effort": 4, "topic": "billing"}}
    e = evaluate(rows, labels)
    assert e["effort_exact_agreement"] == 0.5 and e["effort_within_1"] == 1.0
    assert e["effort_identical_all_runs"] == 0.5 and e["effort_max_spread"] == 1
    assert e["rule_verdict_flip_rate"] == 1.0 and e["topic_agreement"] == 0.5
    assert e["disagreements"][0]["ticket_id"] == 2
    assert "Disagreements" in report_md(e, "b1")


async def test_end_to_end_score_eval_correct(tmp_path):
    store = Store(tmp_path / "t.sqlite")
    labels = load_labels(LABELS)
    batch = await score_tickets([t for t in TICKETS if t["id"] in labels], 3, store)
    rows = store.batch(batch)
    assert len(rows) == 150
    e = evaluate(rows, labels)
    assert e["labelled_tickets"] == 50 and e["runs_per_ticket"] == 3
    assert "Offline mock mode" in report_md(e, batch)

    store.correct(1001, "effort_score", 2, "reviewer disagrees", "abdullah")
    latest = {r["ticket_id"]: r for r in store.latest_per_ticket()}
    assert latest[1001]["effort_score"] == 2 and latest[1001]["corrected"]
    assert store.corrections()[0]["reason"] == "reviewer disagrees"


async def test_high_effort_alerts_and_zendesk_writeback(tmp_path, monkeypatch):
    sent, zd_calls = [], []
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/X")

    def slack_handler(req):
        sent.append(json.loads(req.content))
        return httpx.Response(200, text="ok")

    import triage.integrations as integ
    real_alert = integ.slack_alert
    monkeypatch.setattr("triage.__main__.slack_alert",
                        lambda a, url="": real_alert(a, url, transport=httpx.MockTransport(slack_handler)))

    def zd_handler(req):
        zd_calls.append((req.method, req.url.path, json.loads(req.content or b"{}")))
        return httpx.Response(200, json={"ticket": {}})

    zd = Zendesk("acme", "me@acme.test", "tok", effort_field_id="360001", transport=httpx.MockTransport(zd_handler))
    high = [t for t in TICKETS if t["status"] == "open"][:2]
    low = [t for t in TICKETS if len(t["messages"]) == 3][:2]
    await score_tickets(high + low, 1, Store(tmp_path / "t.sqlite"), alert=True, zendesk=zd)

    assert len(sent) == 2 and "High customer effort (5/5)" in sent[0]["text"]
    assert "acme.zendesk.com/agent/tickets/" in sent[0]["text"]
    puts = [c for c in zd_calls if c[0] == "PUT"]
    assert len(puts) == 8  # ticket update + tags call for each of 4 tickets
    body = next(b for _, p, b in puts if p.endswith(f"/tickets/{high[0]['id']}.json"))["ticket"]
    assert body["custom_fields"] == [{"id": 360001, "value": 5}] and body["comment"]["public"] is False
    tags = next(b for _, p, b in puts if p.endswith(f"/tickets/{high[0]['id']}/tags.json"))["tags"]
    assert "effort_high" in tags and "effort_5" in tags


def test_zendesk_fetch_maps_comments():
    def handler(req):
        if req.url.path.endswith("/users/show_many.json"):
            return httpx.Response(200, json={"users": [{"id": 1, "name": "Priya Raman"}]})
        if req.url.path.endswith("/search.json"):
            return httpx.Response(200, json={"results": [{"id": 7, "subject": "Refund", "requester_id": 1, "status": "open",
                                                          "created_at": "2026-11-01T10:00:00Z", "tags": ["agent_hina"], "via": {"channel": "email"}}]})
        return httpx.Response(200, json={"comments": [
            {"author_id": 1, "created_at": "2026-11-01T10:00:00Z", "plain_body": "Where is my refund?", "body": ""},
            {"author_id": 99, "created_at": "2026-11-01T12:00:00Z", "plain_body": "[Hina] Hi, checking now.", "body": ""},
            {"author_id": 99, "created_at": "2026-11-01T12:05:00Z", "plain_body": "AI effort score: 2/5", "body": "", "public": False}]})

    t = Zendesk("acme", "e", "t", transport=httpx.MockTransport(handler)).fetch_tickets()[0]
    assert t["assignee"] == "hina" and [m["author"] for m in t["messages"]] == ["customer", "agent"]  # internal note skipped
    assert t["requester"]["name"] == "Priya Raman" and t["messages"][1]["name"] == "Hina" and t["messages"][1]["body"] == "Hi, checking now."
    assert ticket_facts(t)["first_response_hours"] == 2.0


def test_slack_without_webhook_just_prints(capsys):
    a = {"ticket_id": 1, "effort_score": 5, "effort_reason": "bad", "rules": {}, "topic": "x", "urgency": "y", "assignee": "z"}
    assert slack_alert(a) is False and "[alert] ticket 1" in capsys.readouterr().out


def test_zendesk_oauth_client_credentials():
    calls = []

    def handler(req):
        calls.append((req.method, str(req.url), json.loads(req.content or b"{}"), req.headers.get("authorization")))
        if req.url.path == "/oauth/tokens":
            return httpx.Response(200, json={"access_token": "tok-123", "token_type": "bearer"})
        return httpx.Response(200, json={"results": []})

    zd = Zendesk("acme", client_id="helpdesk-triage-qa", client_secret="s3cret", transport=httpx.MockTransport(handler))
    assert zd.auth_mode == "oauth"
    zd.fetch_tickets()
    token_call, search_call = calls
    assert token_call[1] == "https://acme.zendesk.com/oauth/tokens"
    assert token_call[2] == {"grant_type": "client_credentials", "client_id": "helpdesk-triage-qa", "client_secret": "s3cret", "scope": "read write"}
    assert search_call[3] == "Bearer tok-123"


def test_zendesk_oauth_failure_is_reported():
    handler = lambda req: httpx.Response(401, json={"error": "invalid_client"})
    with pytest.raises(Exception, match="OAuth token request failed \\(401\\)"):
        Zendesk("acme", client_id="x", client_secret="y", transport=httpx.MockTransport(handler))


async def test_claude_path_over_http(monkeypatch):
    """Same as above but with the API faked at the HTTP level: the client the app really uses."""
    from triage.claude_http import ClaudeHTTP

    monkeypatch.setenv("LLM_MODE", "claude")
    sent = []

    def handler(req):
        sent.append(json.loads(req.content))
        return httpx.Response(200, json={"id": "m", "type": "message", "role": "assistant", "model": "claude-sonnet-5-6",
                                         "stop_reason": "tool_use", "usage": {"input_tokens": 1500, "output_tokens": 250},
                                         "content": [{"type": "tool_use", "id": "t", "name": "record_assessment", "input": {
                                             "topic": "billing", "urgency": "high", "effort_score": 5, "effort_reason": "chased 3 times",
                                             "effort_drivers": ["multiple_contacts"], "rules": [{"rule_id": "R6_closing", "passed": False, "evidence": "no closing"}]}}]})

    client = ClaudeHTTP("sk-test", transport=httpx.MockTransport(handler))
    a = await Scorer(Settings(api_key="sk-test"), client=client).score(TICKETS[0])
    assert a["effort_score"] == 5 and a["rules"]["R6_closing"]["passed"] is False
    assert sent[0]["tool_choice"] == {"type": "auto"} and sent[0]["max_tokens"] == 3000
    assert a["cost_usd"] == pytest.approx((1500 * 3 + 250 * 15) / 1e6)


async def test_scorer_retries_when_model_answers_in_text(monkeypatch):
    from triage.claude_http import ClaudeHTTP

    monkeypatch.setenv("LLM_MODE", "claude")
    calls = []
    good = {"topic": "refund", "urgency": "normal", "effort_score": 2, "effort_reason": "one clarification",
            "effort_drivers": ["clarification"], "rules": []}

    def handler(req):
        calls.append(json.loads(req.content))
        content = ([{"type": "text", "text": "Effort looks low."}] if len(calls) == 1
                   else [{"type": "tool_use", "id": "t", "name": "record_assessment", "input": good}])
        return httpx.Response(200, json={"id": "m", "type": "message", "role": "assistant", "model": "x",
                                         "stop_reason": "end_turn", "usage": {"input_tokens": 10, "output_tokens": 5}, "content": content})

    a = await Scorer(Settings(api_key="k"), client=ClaudeHTTP("k", transport=httpx.MockTransport(handler))).score(TICKETS[0])
    assert a["effort_score"] == 2 and len(calls) == 2 and a["input_tokens"] == 20


def test_zendesk_push_is_idempotent(monkeypatch, capsys):
    import sys
    import triage.__main__ as cli
    created = []

    class FakeZD:
        def __init__(self, *a, **k): pass
        def count_sample_tickets(self): return 10
        def create_sample_ticket(self, t): created.append(t["id"]); return 1

    monkeypatch.setattr(cli, "Zendesk", FakeZD)
    monkeypatch.setattr(sys, "argv", ["triage", "--db", ":memory:", "zendesk-push", "--limit", "10"])
    cli.main()
    assert created == [] and "already in Zendesk" in capsys.readouterr().out


def test_zendesk_waits_on_rate_limit(monkeypatch):
    calls = []
    monkeypatch.setattr("triage.integrations.time.sleep", lambda s: calls.append(("sleep", s)))

    def handler(req):
        calls.append(("req", req.url.path))
        if len([c for c in calls if c[0] == "req"]) < 3:
            return httpx.Response(429, headers={"Retry-After": "44"})
        return httpx.Response(200, json={"count": 3})

    zd = Zendesk("acme", "e", "t", transport=httpx.MockTransport(handler))
    assert zd.count_sample_tickets() == 3
    assert [c for c in calls if c[0] == "sleep"] == [("sleep", 44.0), ("sleep", 44.0)]
