# Case study: Helpdesk triage and QA with Claude

> Own demo project built by Muhammad Abdullah. Not client work.

Claude scores how hard each support ticket was for the customer (1 to 5) and audits every agent reply against a QA rulebook, agreeing with reference labels 94% of the time within one point.

▶️ [Demo video (63 s)](docs/demo.mp4)

## Problem
Support leads review a handful of tickets by hand each week, so they rarely see the customers who had to chase, repeat themselves or wait days. CSAT surveys arrive late and only from the few who answer.

## What I built
- Reads the whole ticket history and computes the facts in code (first reply time, longest wait, number of contacts, agents involved), so the model never does date arithmetic
- Claude returns strict JSON: topic, urgency, effort score, a reason in the customer's voice, effort drivers, and pass/fail with quoted evidence for each of 7 QA rules
- Writes back to Zendesk (Customer effort field, `effort_*` / `topic_*` tags, internal note) and alerts Slack at effort 4 or 5
- Web dashboard: effort by agent and week, agent × rule pass rates, every conversation drawn to scale next to Claude's verdict, corrections, and an accuracy page
- Test harness: agreement with labels, weighted kappa, consistency over 3 runs, cost and latency

## Results
Live run on 24 Dec 2026 with `claude-sonnet-5-6`: 50 labelled tickets × 3 runs, 100 tickets scored once, 10 real Zendesk tickets.

| Measure | Result |
|---|---|
| Exact agreement with reference labels | 78% |
| Within one point | 94% |
| Quadratic weighted kappa | 0.855 |
| Same score on all 3 runs | 92% |
| QA verdicts that changed between runs | 0.6% |
| Cost per ticket | $0.016 |
| Time per ticket | 4.7 s |
| Zendesk tickets written back | 10 of 10 |

The labels come from the scenario each synthetic ticket was written from, so agreement is a sanity check, not a benchmark.

![Ticket page](docs/ticket_detail.png)
