"""Web dashboard for scores, QA results and accuracy, with no extra dependencies.

    python -m triage dashboard            # http://localhost:8501

Built on the standard library so it runs anywhere Python does (no compiled
packages, which some Windows machines block).
"""

from __future__ import annotations

import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .evaluate import evaluate, load_labels
from .facts import ticket_facts
from .rulebook import RULES
from .store import Store

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).parent / "static"
TYPES = {".html": "text/html; charset=utf-8", ".woff2": "font/woff2", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}


class App:
    def __init__(self, db_path: Path, tickets_path: Path, labels_path: Path):
        self.store = Store(db_path)
        self.tickets = {t["id"]: t for t in json.loads(Path(tickets_path).read_text())}
        # conversations pulled from Zendesk by `zendesk-sync` (kept so the dashboard can show them)
        self.zendesk_tickets = {}
        zcache = Path(db_path).parent / "zendesk_tickets.json"
        if zcache.exists():
            self.zendesk_tickets = {t["id"]: t for t in json.loads(zcache.read_text())}
        self.labels = load_labels(labels_path) if Path(labels_path).exists() else {}
        self.zendesk = os.getenv("ZENDESK_SUBDOMAIN", "")

    # ------------------------------------------------------------- views
    def _ticket_meta(self, tid: int) -> dict:
        t = self.tickets.get(tid)
        if t:
            return {"source": "sample", "subject": t["subject"], "requester": t["requester"]["name"], "channel": t.get("channel", "")}
        z = self.zendesk_tickets.get(tid, {})
        return {"source": "zendesk", "subject": z.get("subject") or f"Zendesk ticket #{tid}",
                "requester": (z.get("requester") or {}).get("name", ""), "channel": "zendesk",
                "url": f"https://{self.zendesk}.zendesk.com/agent/tickets/{tid}" if self.zendesk else ""}

    def tickets_view(self) -> dict:
        rows = []
        for a in self.store.latest_per_ticket():
            rows.append({
                "id": a["ticket_id"], **self._ticket_meta(a["ticket_id"]),
                "assignee": a["assignee"], "created_at": a["created_at"], "topic": a["topic"], "urgency": a["urgency"],
                "effort": a["effort_score"], "model_effort": a["model_effort_score"], "corrected": a["corrected"],
                "reason": a["effort_reason"], "drivers": a["effort_drivers"],
                "rules": {k: v["passed"] for k, v in a["rules"].items()},
                "label": self.labels.get(a["ticket_id"], {}).get("effort"),
            })
        latest = self.store.latest_batch()
        mode = self.store.batch(latest)[0]["mode"] if latest else ""
        model = self.store.batch(latest)[0]["model"] if latest else ""
        return {"tickets": rows, "rules": [{"id": r["id"], "text": r["text"]} for r in RULES], "mode": mode, "model": model,
                "corrections": len(self.store.corrections())}

    def ticket_view(self, tid: int) -> dict | None:
        runs = self.store._rows("SELECT * FROM assessments WHERE ticket_id=? ORDER BY id", (tid,))
        if not runs:
            return None
        latest = {r["ticket_id"]: r for r in self.store.latest_per_ticket()}.get(tid) or runs[-1]
        t = self.tickets.get(tid) or self.zendesk_tickets.get(tid)
        return {
            "id": tid, **self._ticket_meta(tid),
            "ticket": t, "facts": ticket_facts(t) if t else latest["facts"],
            "assessment": latest, "label": self.labels.get(tid),
            "history": [{"batch": r["batch_id"], "run": r["run_no"], "effort": r["effort_score"], "scored_at": r["scored_at"]} for r in runs],
            "corrections": [c for c in self.store.corrections() if c["ticket_id"] == tid],
            "rules": [{"id": r["id"], "text": r["text"], "computed": r["computed"]} for r in RULES],
        }

    def eval_view(self) -> dict:
        # the most recent batch that has repeat runs is the test batch
        row = self.store.db.execute(
            "SELECT batch_id FROM assessments GROUP BY batch_id HAVING MAX(run_no) > 1 ORDER BY MAX(id) DESC LIMIT 1").fetchone()
        batch = row[0] if row else self.store.latest_batch()
        if not batch or not self.labels:
            return {"available": False}
        result = evaluate(self.store.batch(batch), self.labels)
        for d in result["disagreements"]:
            d["subject"] = self._ticket_meta(d["ticket_id"])["subject"]
        return {"available": True, "batch": batch, **result}

    def correct(self, tid: int, body: dict) -> dict:
        effort = int(body.get("effort", 0))
        reason = str(body.get("reason", "")).strip()
        if effort not in range(1, 6) or not reason:
            raise ValueError("Give an effort score from 1 to 5 and a reason.")
        self.store.correct(tid, "effort_score", effort, reason, body.get("by") or "dashboard")
        return self.ticket_view(tid)


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, data):
            self._send(code, json.dumps(data, default=str).encode(), "application/json")

        def do_GET(self):
            path = urlparse(self.path).path
            try:
                if path == "/api/tickets":
                    return self._json(200, app.tickets_view())
                if m := re.fullmatch(r"/api/tickets/(\d+)", path):
                    v = app.ticket_view(int(m[1]))
                    return self._json(200, v) if v else self._json(404, {"error": "Ticket not scored"})
                if path == "/api/eval":
                    return self._json(200, app.eval_view())
                if path.startswith("/static/"):
                    f = (STATIC / path[len("/static/"):]).resolve()
                    if STATIC.resolve() in f.parents and f.is_file():
                        return self._send(200, f.read_bytes(), TYPES.get(f.suffix, "application/octet-stream"))
                    return self._json(404, {"error": "not found"})
                return self._send(200, (STATIC / "dashboard.html").read_bytes(), TYPES[".html"])
            except Exception as exc:  # noqa: BLE001 - surface errors to the UI
                return self._json(500, {"error": str(exc)})

        def do_POST(self):
            path = urlparse(self.path).path
            m = re.fullmatch(r"/api/tickets/(\d+)/correct", path)
            if not m:
                return self._json(404, {"error": "not found"})
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
                return self._json(200, app.correct(int(m[1]), body))
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
            except KeyError as exc:
                return self._json(404, {"error": str(exc)})

    return Handler


def serve(port: int = 8501, db: Path | None = None, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    app = App(db or ROOT / "data" / "triage.sqlite", ROOT / "data" / "sample_tickets.json", ROOT / "data" / "labels.csv")
    return ThreadingHTTPServer((host, port), make_handler(app))


def main(port: int = 8501, db: str | None = None) -> None:
    server = serve(port, Path(db) if db else None)
    print(f"Dashboard on http://localhost:{port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
