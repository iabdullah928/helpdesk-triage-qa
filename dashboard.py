"""Streamlit dashboard: effort scores, by agent, over time, QA rule failures, drill-down + corrections.

    streamlit run dashboard.py
"""

from __future__ import annotations

import json
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

from triage.facts import transcript
from triage.rulebook import RULES
from triage.store import Store

ROOT = Path(__file__).parent
st.set_page_config(page_title="Helpdesk effort & QA", layout="wide")
store = Store(ROOT / "data" / "triage.sqlite")
tickets = {t["id"]: t for t in json.loads((ROOT / "data" / "sample_tickets.json").read_text())}

rows = store.latest_per_ticket()
if not rows:
    st.info("No scores yet. Run `python -m triage score` first.")
    st.stop()

df = pd.DataFrame(rows)
df["created"] = pd.to_datetime(df["created_at"])
df["week"] = df["created"].dt.to_period("W").dt.start_time
rule_rows = [{"ticket_id": r["ticket_id"], "assignee": r["assignee"], "rule": rid, "passed": v["passed"]}
             for r in rows for rid, v in r["rules"].items() if v["passed"] is not None]
rules_df = pd.DataFrame(rule_rows)

# ------------------------------------------------------------------ header
mode = df["mode"].iloc[0]
st.title("Helpdesk effort & QA")
st.caption(("🟢 Scored by " + df["model"].iloc[0]) if mode == "claude" else "🟡 Offline mock scores (set ANTHROPIC_API_KEY for Claude)")

with st.sidebar:
    st.header("Filters")
    agents = st.multiselect("Agent", sorted(df["assignee"].unique()), default=sorted(df["assignee"].unique()))
    topics = st.multiselect("Topic", sorted(df["topic"].unique()), default=sorted(df["topic"].unique()))
    min_effort = st.slider("Minimum effort", 1, 5, 1)
view = df[df["assignee"].isin(agents) & df["topic"].isin(topics) & (df["effort_score"] >= min_effort)]
rview = rules_df[rules_df["ticket_id"].isin(view["ticket_id"])]

c = st.columns(5)
c[0].metric("Tickets scored", len(view))
c[1].metric("Avg effort", f"{view['effort_score'].mean():.2f} / 5")
c[2].metric("High effort (4–5)", f"{(view['effort_score'] >= 4).mean():.0%}")
c[3].metric("QA rule pass rate", f"{rview['passed'].mean():.0%}" if len(rview) else "–")
c[4].metric("Human corrections", int(view["corrected"].sum()))

# ------------------------------------------------------------------ charts
left, right = st.columns(2)
with left:
    st.subheader("Effort distribution")
    dist = view.groupby("effort_score").size().reindex(range(1, 6), fill_value=0).reset_index(name="tickets")
    st.altair_chart(alt.Chart(dist).mark_bar(color="#4c6ef5").encode(
        x=alt.X("effort_score:O", title="Effort score"), y=alt.Y("tickets:Q", title="Tickets")), use_container_width=True)
with right:
    st.subheader("Average effort by agent")
    by_agent = view.groupby("assignee").agg(avg_effort=("effort_score", "mean"), tickets=("ticket_id", "count")).reset_index()
    st.altair_chart(alt.Chart(by_agent).mark_bar(color="#f08c00").encode(
        x=alt.X("avg_effort:Q", title="Avg effort", scale=alt.Scale(domain=[0, 5])),
        y=alt.Y("assignee:N", sort="-x", title=None), tooltip=["assignee", alt.Tooltip("avg_effort", format=".2f"), "tickets"]),
        use_container_width=True)

left, right = st.columns(2)
with left:
    st.subheader("Effort over time (weekly)")
    weekly = view.groupby("week").agg(avg_effort=("effort_score", "mean"), tickets=("ticket_id", "count")).reset_index()
    st.altair_chart(alt.Chart(weekly).mark_line(point=True, color="#2b8a3e").encode(
        x=alt.X("week:T", title=None), y=alt.Y("avg_effort:Q", title="Avg effort", scale=alt.Scale(domain=[1, 5])),
        tooltip=["week:T", alt.Tooltip("avg_effort", format=".2f"), "tickets"]), use_container_width=True)
with right:
    st.subheader("QA rule pass rate by agent")
    if len(rview):
        heat = rview.groupby(["assignee", "rule"])["passed"].mean().reset_index()
        st.altair_chart(alt.Chart(heat).mark_rect().encode(
            x=alt.X("rule:N", title=None, axis=alt.Axis(labelAngle=-30)), y=alt.Y("assignee:N", title=None),
            color=alt.Color("passed:Q", title="Pass rate", scale=alt.Scale(scheme="redyellowgreen", domain=[0, 1])),
            tooltip=["assignee", "rule", alt.Tooltip("passed", format=".0%")]), use_container_width=True)

# ------------------------------------------------------------------ tables
st.subheader("Highest-effort tickets")
table = view.sort_values(["effort_score", "created"], ascending=[False, False])[
    ["ticket_id", "effort_score", "topic", "urgency", "assignee", "effort_reason", "corrected"]]
st.dataframe(table, hide_index=True, use_container_width=True)

st.subheader("Ticket detail")
tid = st.selectbox("Ticket", table["ticket_id"].tolist())
if tid:
    a = next(r for r in rows if r["ticket_id"] == tid)
    l, r = st.columns([3, 2])
    with l:
        st.code(transcript(tickets[tid]) if tid in tickets else "(ticket not in local sample)", language=None, wrap_lines=True)
    with r:
        st.markdown(f"**Effort {a['effort_score']}/5**" + (f" (model said {a['model_effort_score']}, corrected)" if a["corrected"] else ""))
        st.write(a["effort_reason"])
        st.markdown("**Drivers:** " + (", ".join(a["effort_drivers"]) or "none"))
        st.markdown(f"**Facts:** first reply {a['facts']['first_response_hours']} h · {a['facts']['customer_messages']} customer messages · agents {', '.join(a['facts']['agents_involved'])}")
        st.markdown("**QA rulebook**")
        texts = {x["id"]: x["text"] for x in RULES}
        for rid, v in a["rules"].items():
            icon = "✅" if v["passed"] else ("❌" if v["passed"] is False else "➖")
            st.markdown(f"{icon} `{rid}`: {v['evidence']}", help=texts[rid])
        with st.form(f"correct_{tid}"):
            st.markdown("**Correct the score**")
            new = st.number_input("Effort", 1, 5, int(a["effort_score"]))
            why = st.text_input("Reason")
            if st.form_submit_button("Save correction") and why:
                store.correct(tid, "effort_score", int(new), why, "dashboard")
                st.success("Correction logged.")
                st.rerun()

corr = store.corrections()
if corr:
    st.subheader("Correction log")
    st.dataframe(pd.DataFrame(corr)[["at", "ticket_id", "model_value", "human_value", "reason", "corrected_by"]], hide_index=True, use_container_width=True)
