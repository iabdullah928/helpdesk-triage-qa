"""Accuracy vs human labels and consistency across repeated runs."""

from __future__ import annotations

import csv
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path


def load_labels(path: str | Path) -> dict[int, dict]:
    with open(path, newline="") as fh:
        return {int(r["ticket_id"]): {"effort": int(r["effort"]), "topic": r.get("topic", "")} for r in csv.DictReader(fh)}


def quadratic_weighted_kappa(a: list[int], b: list[int], k: int = 5) -> float:
    """Agreement on an ordinal 1..k scale, corrected for chance (1 = perfect, 0 = chance)."""
    if not a:
        return 0.0
    n = len(a)
    obs = [[0] * k for _ in range(k)]
    for x, y in zip(a, b):
        obs[x - 1][y - 1] += 1
    ha = [sum(1 for x in a if x == i + 1) for i in range(k)]
    hb = [sum(1 for y in b if y == i + 1) for i in range(k)]
    num = den = 0.0
    for i in range(k):
        for j in range(k):
            w = (i - j) ** 2 / (k - 1) ** 2
            num += w * obs[i][j]
            den += w * ha[i] * hb[j] / n
    return round(1 - num / den, 3) if den else 1.0


def evaluate(rows: list[dict], labels: dict[int, dict]) -> dict:
    runs: dict[int, list[dict]] = defaultdict(list)
    for r in rows:
        runs[r["ticket_id"]].append(r)

    labelled = [tid for tid in runs if tid in labels]
    first = {tid: sorted(runs[tid], key=lambda r: r["run_no"])[0] for tid in labelled}
    model = [first[t]["effort_score"] for t in labelled]
    human = [labels[t]["effort"] for t in labelled]
    exact = sum(m == h for m, h in zip(model, human))
    within1 = sum(abs(m - h) <= 1 for m, h in zip(model, human))
    topic_ok = sum(first[t]["topic"] == labels[t]["topic"] for t in labelled if labels[t]["topic"])

    multi = {t: [r["effort_score"] for r in rs] for t, rs in runs.items() if len(rs) > 1}
    all_same = sum(len(set(v)) == 1 for v in multi.values())
    spread = [max(v) - min(v) for v in multi.values()]
    rule_flips = 0
    rule_total = 0
    for t, rs in runs.items():
        if len(rs) < 2:
            continue
        for rid in rs[0]["rules"]:
            vals = {str(r["rules"][rid]["passed"]) for r in rs}
            rule_total += 1
            rule_flips += len(vals) > 1

    disagreements = [
        {"ticket_id": t, "human": labels[t]["effort"], "model": first[t]["effort_score"], "reason": first[t]["effort_reason"]}
        for t in labelled if first[t]["effort_score"] != labels[t]["effort"]
    ]
    cost = [r["cost_usd"] for r in rows]
    lat = [r["latency_ms"] for r in rows]
    return {
        "mode": rows[0]["mode"] if rows else "",
        "model": rows[0]["model"] if rows else "",
        "labelled_tickets": len(labelled),
        "effort_exact_agreement": round(exact / len(labelled), 3) if labelled else 0,
        "effort_within_1": round(within1 / len(labelled), 3) if labelled else 0,
        "effort_weighted_kappa": quadratic_weighted_kappa(model, human),
        "topic_agreement": round(topic_ok / len(labelled), 3) if labelled else 0,
        "tickets_with_repeat_runs": len(multi),
        "runs_per_ticket": max((len(v) for v in runs.values()), default=0),
        "effort_identical_all_runs": round(all_same / len(multi), 3) if multi else None,
        "effort_max_spread": max(spread) if spread else None,
        "rule_verdict_flip_rate": round(rule_flips / rule_total, 3) if rule_total else None,
        "assessments": len(rows),
        "avg_cost_per_ticket_usd": round(statistics.mean(cost), 5) if cost else 0,
        "avg_latency_s": round(statistics.mean(lat) / 1000, 2) if lat else 0,
        "confusion": confusion(model, human),
        "disagreements": disagreements,
    }


def confusion(model: list[int], human: list[int]) -> list[list[int]]:
    m = [[0] * 5 for _ in range(5)]
    for x, y in zip(human, model):
        m[x - 1][y - 1] += 1
    return m


def report_md(e: dict, batch_id: str) -> str:
    warn = ("\n> ⚠️ **Offline mock mode.** These numbers come from keyword rules, not Claude. "
            "Set `ANTHROPIC_API_KEY` and re-run for real results.\n" if e["mode"] == "mock" else "")
    conf = "\n".join(f"| **{i + 1}** | " + " | ".join(str(c) for c in row) + " |" for i, row in enumerate(e["confusion"]))
    dis = "\n".join(f"| {d['ticket_id']} | {d['human']} | {d['model']} | {d['reason']} |" for d in e["disagreements"]) or "| – | – | – | – |"
    pct = lambda v: "–" if v is None else f"{v:.0%}"
    return f"""# Effort scoring: test report
Batch `{batch_id}` · model `{e['model']}` · {datetime.now(timezone.utc).date()}
{warn}
## Agreement with human labels ({e['labelled_tickets']} tickets)
| Metric | Value |
|---|---:|
| Effort score: exact match | **{pct(e['effort_exact_agreement'])}** |
| Effort score: within ±1 | **{pct(e['effort_within_1'])}** |
| Quadratic weighted kappa (1 = perfect, 0 = chance) | {e['effort_weighted_kappa']} |
| Topic match | {pct(e['topic_agreement'])} |

## Consistency ({e['runs_per_ticket']} runs per ticket, {e['tickets_with_repeat_runs']} tickets)
| Metric | Value |
|---|---:|
| Same effort score on every run | **{pct(e['effort_identical_all_runs'])}** |
| Largest spread between runs | {e['effort_max_spread']} |
| QA rule verdicts that changed between runs | {pct(e['rule_verdict_flip_rate'])} |

## Cost and speed
| Metric | Value |
|---|---:|
| Assessments | {e['assessments']} |
| Avg cost per ticket | ${e['avg_cost_per_ticket_usd']} |
| Avg latency per ticket | {e['avg_latency_s']} s |

## Confusion matrix (rows = human, columns = model)
| | 1 | 2 | 3 | 4 | 5 |
|---|---|---|---|---|---|
{conf}

## Disagreements (review these; log a correction if the model was right)
| Ticket | Human | Model | Model's reason |
|---|---:|---:|---|
{dis}
"""
