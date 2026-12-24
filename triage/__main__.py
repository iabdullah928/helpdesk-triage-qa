"""CLI.

    python -m triage score                         # all 100 sample tickets, once
    python -m triage score --labelled --runs 3     # the 50 labelled tickets, 3 runs each (for the test report)
    python -m triage eval                          # writes reports/eval_report.md
    python -m triage correct 1042 --effort 4 --reason "Customer had to chase twice"
    python -m triage dashboard                     # web dashboard on http://localhost:8501
    python -m triage zendesk-push --limit 10       # load sample tickets into a Zendesk trial
    python -m triage zendesk-sync                  # pull from Zendesk, score, write back, alert
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path

from dotenv import load_dotenv

from .evaluate import evaluate, load_labels, report_md
from .integrations import IntegrationError, Zendesk, slack_alert
from .scorer import Scorer
from .store import Store

ROOT = Path(__file__).resolve().parent.parent
TICKETS = ROOT / "data" / "sample_tickets.json"
LABELS = ROOT / "data" / "labels.csv"


def load_tickets(path: Path = TICKETS) -> list[dict]:
    return json.loads(path.read_text())


async def score_tickets(tickets: list[dict], runs: int, store: Store, concurrency: int = 5,
                        alert: bool = False, zendesk: Zendesk | None = None, scorer: Scorer | None = None) -> str:
    scorer = scorer or Scorer()
    batch = store.new_batch()
    threshold = int(os.getenv("EFFORT_ALERT_THRESHOLD", 4))
    sem = asyncio.Semaphore(concurrency)
    done = 0

    async def one(t: dict, run_no: int):
        nonlocal done
        async with sem:
            for attempt in range(3):
                try:
                    a = await scorer.score(t)
                    break
                except Exception as exc:  # noqa: BLE001 - API hiccups are retried, then logged
                    if attempt == 2:
                        print(f"  x ticket {t['id']} run {run_no}: {exc}")
                        return
                    await asyncio.sleep(2 ** attempt)
        store.save(batch, run_no, a)
        done += 1
        if run_no == 1:
            if zendesk:
                try:
                    zendesk.write_back(a)
                    store.log_writeback(a["ticket_id"], "zendesk", "ok")
                except IntegrationError as exc:
                    store.log_writeback(a["ticket_id"], "zendesk", "error", str(exc))
            if alert and a["effort_score"] >= threshold:
                try:
                    slack_alert(a, zendesk.ticket_url(a["ticket_id"]) if zendesk else "")
                except IntegrationError as exc:
                    print(f"  x alert failed: {exc}")
        if done % 10 == 0:
            print(f"  {done} assessments...")

    print(f"Scoring {len(tickets)} tickets x {runs} run(s) with {scorer.mode} ({scorer.s.model if scorer.mode == 'claude' else 'offline mock'})")
    await asyncio.gather(*(one(t, r) for r in range(1, runs + 1) for t in tickets))
    return batch


def main() -> None:
    load_dotenv()
    ap = argparse.ArgumentParser(prog="triage")
    ap.add_argument("--db", default=str(ROOT / "data" / "triage.sqlite"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("score")
    s.add_argument("--runs", type=int, default=1)
    s.add_argument("--labelled", action="store_true", help="only tickets in data/labels.csv")
    s.add_argument("--ids", type=lambda x: [int(i) for i in x.split(",")])
    s.add_argument("--alert", action="store_true", help="post high-effort tickets to Slack")
    s.add_argument("--concurrency", type=int, default=5)
    e = sub.add_parser("eval")
    e.add_argument("--batch")
    e.add_argument("--out", default=str(ROOT / "reports" / "eval_report.md"))
    c = sub.add_parser("correct")
    c.add_argument("ticket_id", type=int)
    c.add_argument("--effort", type=int, required=True, choices=range(1, 6))
    c.add_argument("--reason", required=True)
    c.add_argument("--by", default="reviewer")
    zp = sub.add_parser("zendesk-push")
    zp.add_argument("--limit", type=int, default=100, help="how many sample tickets to create")
    d = sub.add_parser("dashboard", help="open the web dashboard")
    d.add_argument("--port", type=int, default=8501)
    z = sub.add_parser("zendesk-sync")
    z.add_argument("--query", default="type:ticket tags:demo_sample")
    z.add_argument("--no-alert", action="store_true")
    args = ap.parse_args()
    store = Store(args.db)

    if args.cmd == "score":
        tickets = load_tickets()
        if args.labelled:
            labels = load_labels(LABELS)
            tickets = [t for t in tickets if t["id"] in labels]
        if args.ids:
            tickets = [t for t in tickets if t["id"] in args.ids]
        batch = asyncio.run(score_tickets(tickets, args.runs, store, args.concurrency, alert=args.alert))
        print(f"Done. Batch {batch}. Next: python -m triage eval   or   python -m triage dashboard")
    elif args.cmd == "eval":
        batch = args.batch or store.latest_batch()
        if not batch:
            raise SystemExit("Nothing scored yet: run `python -m triage score --labelled --runs 3` first")
        result = evaluate(store.batch(batch), load_labels(LABELS))
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(report_md(result, batch))
        print(json.dumps({k: v for k, v in result.items() if k not in ("confusion", "disagreements")}, indent=2))
        print(f"Report: {args.out}")
    elif args.cmd == "correct":
        store.correct(args.ticket_id, "effort_score", args.effort, args.reason, args.by)
        print(f"Logged correction for ticket {args.ticket_id}: effort -> {args.effort}")
    elif args.cmd == "dashboard":
        from .web import main as web_main

        web_main(args.port, args.db)
    elif args.cmd == "zendesk-push":
        zd = Zendesk()
        existing = zd.count_sample_tickets()
        if existing >= args.limit:
            print(f"  {existing} demo_sample tickets already in Zendesk; not creating more (re-runs stay idempotent)")
            return
        for t in load_tickets()[existing: args.limit]:
            print(f"  created Zendesk ticket {zd.create_sample_ticket(t)} from sample {t['id']}")
    elif args.cmd == "zendesk-sync":
        zd = Zendesk()
        tickets = zd.fetch_tickets(args.query)
        cache = Path(args.db).parent / "zendesk_tickets.json"  # lets the dashboard show these conversations
        cache.write_text(json.dumps(tickets, indent=2, ensure_ascii=False))
        batch = asyncio.run(score_tickets(tickets, 1, store, alert=not args.no_alert, zendesk=zd))
        print(f"Scored and wrote back {len(tickets)} Zendesk tickets (batch {batch})")


if __name__ == "__main__":
    main()
