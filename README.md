# Helpdesk Triage & QA with Claude

Claude reads each support ticket **with its full history** and returns topic, urgency, a **customer effort score (1–5) with a reason**, and a pass/fail verdict for every item in the company's **QA rulebook**. Scores are written back to **Zendesk** (custom field, tags, private note), high-effort tickets alert **Slack**, and a **web dashboard** shows effort by agent and over time, every conversation next to Claude's verdict, and how far the scores can be trusted. A test harness measures **agreement with human labels** and **consistency across 3 runs**, and logs every human correction.

> Own demo project built by Muhammad Abdullah. Not client work.

## Demo
▶️ **Loom:** _add link after recording_

🎬 **Demo video:** [docs/demo.mp4](docs/demo.mp4) · **Case study:** [CASE_STUDY.md](CASE_STUDY.md)

![Dashboard](docs/dashboard.png)

## What it does
- **Reads the whole ticket**, not just the first message: every customer and agent message with timestamps
- **Facts computed in code** (first-response time, longest wait, number of contacts, agents involved, SLA) are handed to Claude, so the model judges and never does date arithmetic
- **Structured output**: a tool call returns strict JSON (retried once if the model replies in prose) (`topic`, `urgency`, `effort_score`, `effort_reason`, `effort_drivers`, per-rule `passed` + `evidence` quote)
- **QA rulebook** in [`triage/rulebook.py`](triage/rulebook.py): greeting, empathy, *no asking for info already given*, 4-hour first-response SLA (checked in code), clear next step, closing, warm handoff. Edit it to match a client's own guidelines.
- **Write-back to Zendesk**: number field "Customer effort", tags `effort_4` / `effort_high` / `topic_refund`, and an internal note with the reason and failed rules
- **Slack alert** when effort ≥ 4 (configurable), with a link to the ticket
- **Dashboard** (`python -m triage dashboard`, no extra installs): effort distribution, weekly trend, agents × QA-rule pass rates, highest-effort tickets in the customer's words, what drives effort; a searchable ticket list; a **ticket page** that lays the conversation out on a time scale (long waits are visibly long) next to Claude's score, reason, measured facts, rule verdicts with quoted evidence, run-to-run consistency and a **correction form**; and an **Accuracy** page with the agreement numbers, confusion matrix and every disagreement
- **Test report** (`reports/eval_report.md`): exact and ±1 agreement with human labels, weighted kappa, confusion matrix, same-score-on-all-3-runs %, rule verdict flip rate, cost and latency per ticket, plus every disagreement listed for review

![Ticket detail](docs/ticket_detail.png)

## Data
`data/sample_tickets.json` has **100 synthetic tickets** for a fictional store (made-up customers and agents, multi-message histories: quick fixes, clarifying questions, repeated-information requests, handoffs, unresolved escalations). `data/labels.csv` holds **reference effort labels for 50 of them**, taken from the scenario each ticket was written from. **Review and adjust these labels yourself before quoting accuracy.** That is the human-labelling step.

You can also use your own tickets: export them to the same JSON shape, or pull them straight from Zendesk with `zendesk-sync`.

## How to run
```bash
python -m venv .venv && source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                     # add ANTHROPIC_API_KEY for real scores
pytest                                                   # 19 tests

python -m triage score                                   # score all 100 tickets
python -m triage score --labelled --runs 3               # 50 labelled tickets x 3 runs, for the test report
python -m triage eval                                    # -> reports/eval_report.md
python -m triage correct 1042 --effort 4 --reason "Customer had to chase twice"
python -m triage dashboard                               # http://localhost:8501
```
Without an API key everything runs on a clearly labelled **offline mock** (keyword and count rules). Its numbers are not meaningful: the report and dashboard say so. Use Claude for the real test report.

### Zendesk (14-day free trial)
1. Admin Center → Apps and integrations → APIs → **OAuth clients** → Add OAuth client, client kind **Confidential**. Copy the secret shown after saving. (New Zendesk accounts can't create API tokens any more; older accounts can still use `ZENDESK_EMAIL` + `ZENDESK_API_TOKEN` instead.)
2. Admin Center → Objects and rules → **Ticket fields**: add a *Number* field "Customer effort" and note its id.
3. Fill `ZENDESK_SUBDOMAIN`, `ZENDESK_OAUTH_CLIENT_ID`, `ZENDESK_OAUTH_CLIENT_SECRET` and `ZENDESK_EFFORT_FIELD_ID` in `.env`, then:
```bash
python -m triage zendesk-push --limit 10   # loads sample tickets (tagged demo_sample) with their message history
python -m triage zendesk-sync      # pulls them back with comments, scores, writes field + tags + internal note, alerts Slack
```

### Slack
Create an incoming webhook for `#support-alerts` and set `SLACK_WEBHOOK_URL`. Add `--alert` to `score` to alert on the local sample.

## Results
Live run on 24 Dec 2026 with `claude-sonnet-5-6`: 50 labelled tickets x 3 runs (150 assessments), plus 100 tickets scored once.

| Metric | Value |
|---|---|
| Effort: exact agreement with reference labels | **78%** |
| Effort: within ±1 | **94%** |
| Quadratic weighted kappa | **0.855** |
| Topic agreement | 80% |
| Same effort score on all 3 runs | **92%** (largest spread on one ticket: 3) |
| QA rule verdicts that changed between runs | 0.6% |
| Avg cost per ticket | **$0.016** |
| Avg time per ticket | 4.7 s |

Zendesk (trial account, OAuth): 10 sample tickets created with their history, then scored, with the **Customer effort** field, `effort_*` / `topic_*` / `effort_high` tags and an internal note written back to each ticket.

Reading the disagreements is the useful part: in several "how-to" tickets the sample data's agent reply answers a different question than the customer asked (a quirk of the ticket generator), and Claude scored those higher because the question was never answered. That's arguably the right call, so those labels should be corrected rather than the model.

The reference labels come from the scenario each synthetic ticket was written from (see [Data](#data)), so treat agreement as a sanity check rather than a benchmark. Re-label a real sample by hand before quoting accuracy to a client. Every disagreement is listed in `reports/eval_report.md` for review.

## Project layout
```
triage/rulebook.py       QA rules + effort rubric (edit per client)
triage/facts.py          timings and counts computed from the ticket history
triage/prompts.py        system prompt + JSON schema (tool call)
triage/scorer.py         Claude scorer (+ offline mock), merges computed rules, tracks cost
triage/evaluate.py       agreement, kappa, consistency, confusion matrix, report
triage/integrations.py   Zendesk (push, pull, write-back) and Slack alerts
triage/store.py          SQLite: every run, corrections, write-back log
triage/__main__.py       CLI
triage/web.py            dashboard server (standard library) + JSON API
triage/static/           dashboard page and self-hosted fonts
```
