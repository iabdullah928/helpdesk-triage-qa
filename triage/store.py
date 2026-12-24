"""SQLite: every assessment (each run kept for consistency checks), human corrections, write-backs."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS assessments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  batch_id TEXT, run_no INTEGER, ticket_id INTEGER, assignee TEXT, created_at TEXT,
  topic TEXT, urgency TEXT, effort_score INTEGER, effort_reason TEXT, effort_drivers TEXT,
  rules TEXT, facts TEXT, mode TEXT, model TEXT,
  input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL, latency_ms INTEGER, scored_at TEXT
);
CREATE TABLE IF NOT EXISTS corrections (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id INTEGER, assessment_id INTEGER,
  field TEXT, model_value TEXT, human_value TEXT, reason TEXT, corrected_by TEXT, at TEXT
);
CREATE TABLE IF NOT EXISTS writebacks (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id INTEGER, target TEXT, status TEXT, detail TEXT, at TEXT
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str | Path = "data/triage.sqlite"):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    @staticmethod
    def new_batch() -> str:
        return uuid.uuid4().hex[:8]

    def save(self, batch_id: str, run_no: int, a: dict) -> int:
        cur = self.db.execute(
            """INSERT INTO assessments (batch_id, run_no, ticket_id, assignee, created_at, topic, urgency, effort_score,
               effort_reason, effort_drivers, rules, facts, mode, model, input_tokens, output_tokens, cost_usd, latency_ms, scored_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (batch_id, run_no, a["ticket_id"], a["assignee"], a["created_at"], a["topic"], a["urgency"], a["effort_score"],
             a["effort_reason"], json.dumps(a["effort_drivers"]), json.dumps(a["rules"]), json.dumps(a["facts"]),
             a["mode"], a["model"], a["input_tokens"], a["output_tokens"], a["cost_usd"], a["latency_ms"], now()),
        )
        self.db.commit()
        return cur.lastrowid

    def _rows(self, sql: str, args=()) -> list[dict]:
        out = []
        for r in self.db.execute(sql, args):
            d = dict(r)
            for k in ("effort_drivers", "rules", "facts"):
                if k in d and d[k]:
                    d[k] = json.loads(d[k])
            out.append(d)
        return out

    def latest_batch(self) -> str | None:
        r = self.db.execute("SELECT batch_id FROM assessments ORDER BY id DESC LIMIT 1").fetchone()
        return r[0] if r else None

    def batch(self, batch_id: str) -> list[dict]:
        return self._rows("SELECT * FROM assessments WHERE batch_id=? ORDER BY ticket_id, run_no", (batch_id,))

    def latest_per_ticket(self) -> list[dict]:
        """The most recent run-1 assessment of each ticket, with any human correction applied."""
        rows = self._rows(
            """SELECT a.* FROM assessments a JOIN (SELECT ticket_id, MAX(id) mid FROM assessments WHERE run_no=1 GROUP BY ticket_id) m
               ON a.id = m.mid ORDER BY a.ticket_id"""
        )
        corr = {r["ticket_id"]: r for r in self._rows(
            "SELECT * FROM corrections WHERE id IN (SELECT MAX(id) FROM corrections WHERE field='effort_score' GROUP BY ticket_id)")}
        for r in rows:
            c = corr.get(r["ticket_id"])
            r["model_effort_score"] = r["effort_score"]
            r["corrected"] = bool(c)
            if c:
                r["effort_score"] = int(c["human_value"])
                r["correction_reason"] = c["reason"]
        return rows

    def correct(self, ticket_id: int, field: str, human_value, reason: str, by: str = "reviewer") -> None:
        row = self.db.execute("SELECT id, effort_score, topic, urgency FROM assessments WHERE ticket_id=? ORDER BY id DESC LIMIT 1",
                              (ticket_id,)).fetchone()
        if not row:
            raise KeyError(f"ticket {ticket_id} has not been scored")
        self.db.execute(
            "INSERT INTO corrections (ticket_id, assessment_id, field, model_value, human_value, reason, corrected_by, at) VALUES (?,?,?,?,?,?,?,?)",
            (ticket_id, row["id"], field, str(row[field]), str(human_value), reason, by, now()),
        )
        self.db.commit()

    def corrections(self) -> list[dict]:
        return self._rows("SELECT * FROM corrections ORDER BY id DESC")

    def log_writeback(self, ticket_id: int, target: str, status: str, detail: str = "") -> None:
        self.db.execute("INSERT INTO writebacks (ticket_id, target, status, detail, at) VALUES (?,?,?,?,?)",
                        (ticket_id, target, status, detail[:500], now()))
        self.db.commit()
