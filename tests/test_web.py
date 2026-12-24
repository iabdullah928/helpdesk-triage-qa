import json
import threading
import urllib.request

import pytest

from triage.__main__ import LABELS, TICKETS, load_tickets, score_tickets
from triage.store import Store
from triage.web import App, make_handler, STATIC
from http.server import ThreadingHTTPServer


@pytest.fixture(autouse=True)
def mock_mode(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "mock")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


@pytest.fixture
async def server(tmp_path):
    db = tmp_path / "t.sqlite"
    store = Store(db)
    tickets = load_tickets(TICKETS)[:12]
    await score_tickets(tickets, 1, store)                          # one run of 12 tickets
    await score_tickets(tickets[:10], 3, store)                      # a labelled-style batch with 3 runs
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(App(db, TICKETS, LABELS)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def get(url):
    with urllib.request.urlopen(url) as r:
        return r.status, r.headers.get("content-type"), r.read()


def post(url, data):
    req = urllib.request.Request(url, json.dumps(data).encode(), {"content-type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


async def test_pages_and_fonts(server):
    code, ctype, body = get(server + "/")
    assert code == 200 and "text/html" in ctype and b"Ticket QA" in body
    font = next(STATIC.glob("fonts/*.woff2")).name
    assert get(f"{server}/static/fonts/{font}")[0] == 200
    with pytest.raises(urllib.error.HTTPError):
        get(server + "/static/../web.py")


async def test_ticket_list_detail_and_eval(server):
    d = json.loads(get(server + "/api/tickets")[2])
    assert len(d["tickets"]) == 12 and d["mode"] == "mock"
    t = json.loads(get(f"{server}/api/tickets/{d['tickets'][0]['id']}")[2])
    assert t["ticket"]["messages"] and t["facts"]["customer_messages"] >= 1 and t["assessment"]["rules"]
    assert len(t["history"]) in (1, 4)  # 1 single run, plus 3 repeat runs for the first 10
    e = json.loads(get(server + "/api/eval")[2])
    assert e["available"] and e["runs_per_ticket"] == 3


async def test_correction_overrides_score(server):
    tid = json.loads(get(server + "/api/tickets")[2])["tickets"][0]["id"]
    assert post(f"{server}/api/tickets/{tid}/correct", {"effort": 9, "reason": "x"})[0] == 400
    code, _ = post(f"{server}/api/tickets/{tid}/correct", {"effort": 5, "reason": "Customer chased twice"})
    assert code == 200
    row = next(x for x in json.loads(get(server + "/api/tickets")[2])["tickets"] if x["id"] == tid)
    assert row["effort"] == 5 and row["corrected"]
