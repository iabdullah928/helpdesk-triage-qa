"""Generates the 100 synthetic sample tickets in data/ (already committed).

    python -m triage.sample_data

The tickets are fictional (store "Brightway Home", made-up customers) and
written from scenarios with a designed effort level, which is where the
reference labels in data/labels.csv come from. Review and correct those
labels yourself before quoting accuracy: that is the human-labelling step.

To use a public dataset instead, see triage.data.load_csv().
"""

from __future__ import annotations

import csv
import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CUSTOMERS = ["Amna Siddiqui", "James Carter", "Fatima Noor", "Liam Walsh", "Priya Raman", "Usman Tariq", "Emily Chen",
             "Carlos Mendes", "Zara Ahmed", "Noah Fischer", "Ayesha Khan", "Olivia Brown", "Hamza Ali", "Sofia Rossi",
             "Daniel Kim", "Mariam Javed", "Ethan Moore", "Nadia Hussain", "Lucas Martin", "Sana Iqbal"]

# agent -> profile: greet, empathy, close, repeat_ask (prob of asking for info already given), slow (hours to first reply)
AGENTS = {
    "Hina": dict(greet=0.95, empathy=0.9, close=0.95, repeat_ask=0.03, slow=(0.3, 2.0)),
    "Omar": dict(greet=0.85, empathy=0.7, close=0.85, repeat_ask=0.08, slow=(0.5, 3.0)),
    "Bilal": dict(greet=0.35, empathy=0.3, close=0.3, repeat_ask=0.1, slow=(0.2, 1.5)),
    "Sara": dict(greet=0.8, empathy=0.75, close=0.8, repeat_ask=0.45, slow=(0.5, 3.5)),
    "Danish": dict(greet=0.75, empathy=0.6, close=0.7, repeat_ask=0.12, slow=(5.0, 22.0)),
}

TOPICS = {
    "shipping": {
        "subjects": ["Where is my order?", "Order hasn't arrived", "Tracking not updating", "Delivery late"],
        "openers": [
            "Hi, I ordered a stand mixer on {date} (order {order}) and it still hasn't arrived. Tracking hasn't moved in 4 days.",
            "My order {order} was supposed to arrive yesterday. Can you tell me where it is?",
            "Tracking for {order} says 'label created' for a week now. Is it actually shipped?",
        ],
        "info": "your order number", "value": "{order}",
        "fix": "I've checked with the courier: your parcel was held at the local depot. It's been released and will be delivered tomorrow before 6pm. Here's the updated tracking link: track.brightway.test/{order}",
    },
    "refund": {
        "subjects": ["Refund not received", "Where is my refund?", "Refund for returned item"],
        "openers": [
            "I returned the air fryer from order {order} two weeks ago and still have no refund.",
            "Hello, you confirmed my return for {order} on the 3rd but the money isn't back on my card.",
            "I'd like to know the status of my refund for order {order}. The courier shows you received it.",
        ],
        "info": "your order number and the last 4 digits of the card", "value": "{order}, card ending 4417",
        "fix": "Your refund of $89.99 for {order} was processed today. Card refunds take 3-5 business days to appear; the reference is RF-{order}.",
    },
    "billing": {
        "subjects": ["Charged twice", "Double charge on my card", "Wrong amount charged"],
        "openers": [
            "I was charged twice for order {order}. Two payments of $64.50 on my statement.",
            "My card shows two charges for the same order ({order}). Please fix this.",
            "I was charged $120 but my order {order} total was $95.",
        ],
        "info": "your order number and a screenshot of the charges", "value": "{order} (screenshot attached)",
        "fix": "You're right: the second charge on {order} was a duplicate authorisation. I've voided it, so it will drop off your statement within 2 business days.",
    },
    "account": {
        "subjects": ["Can't log in", "Password reset not working", "Locked out of account"],
        "openers": [
            "I can't log in. The password reset email never arrives. My email is {email}.",
            "My account is locked after too many attempts. Email on the account: {email}.",
            "Reset link says 'expired' every time I click it. Account email {email}.",
        ],
        "info": "the email address on your account", "value": "{email}",
        "fix": "I've unlocked your account and sent a fresh reset link to {email}; it's valid for 24 hours. If it's not in your inbox, please check spam for 'Brightway Home'.",
    },
    "defect": {
        "subjects": ["Product stopped working", "Kettle leaking", "Item arrived damaged"],
        "openers": [
            "The kettle from order {order} started leaking after a week. It's dangerous to use.",
            "My blender (order {order}) arrived with a cracked jug. Photo attached.",
            "The vacuum from {order} stopped charging after 10 days.",
        ],
        "info": "your order number and a photo of the damage", "value": "{order} (photo attached)",
        "fix": "Sorry about that. I've arranged a free replacement for {order}, shipping today, and a prepaid return label for the faulty unit is in your inbox.",
    },
    "howto": {
        "subjects": ["How do I change my delivery address?", "How to use a discount code", "Question about warranty"],
        "openers": [
            "How do I change the delivery address on order {order}? I'm moving this week.",
            "My discount code WINTER15 isn't working at checkout. What am I doing wrong?",
            "Does the 2-year warranty cover the coffee machine from order {order} if I bought it on sale?",
        ],
        "info": "your order number", "value": "{order}",
        "fix": "Done: I've updated the address on {order}. For future orders you can change it under Account > Orders > Edit address until the order ships.",
    },
}

DRIVERS_BY_EFFORT = {1: [], 2: ["clarification"], 3: ["repeated_info", "long_wait"], 4: ["transfer", "repeated_info", "multiple_contacts"],
                     5: ["multiple_contacts", "repeated_info", "transfer", "unresolved"]}


def _agent_msg(rng, agent, prof, first_name, body, first=False, last=False):
    parts = []
    if rng.random() < prof["greet"]:
        parts.append(f"Hi {first_name},")
    if first and rng.random() < prof["empathy"]:
        parts.append(rng.choice(["Thanks for reaching out, and sorry for the trouble.", "I'm sorry about this, I understand how frustrating it is.", "Thanks for your patience, I'm sorry this happened."]))
    parts.append(body)
    if last and rng.random() < prof["close"]:
        parts.append(rng.choice(["Is there anything else I can help with?", "Let me know if there's anything else I can do.", "Happy to help with anything else."]))
    parts.append(f"{agent}, Brightway Home Support")
    return "\n\n".join(parts)


def make_ticket(rng: random.Random, tid: int, effort: int, created: datetime) -> dict:
    topic = rng.choice(list(TOPICS))
    t = TOPICS[topic]
    agent = rng.choice(list(AGENTS))
    prof = AGENTS[agent]
    name = rng.choice(CUSTOMERS)
    first = name.split()[0]
    order = f"BW-{rng.randint(40000, 99999)}"
    email = f"{first.lower()}.{name.split()[1].lower()}@mail.test"
    fmt = dict(order=order, email=email, date=(created - timedelta(days=rng.randint(5, 12))).strftime("%b %d"))
    msgs, now = [], created

    def add(author, who, body, gap_h):
        nonlocal now
        now += timedelta(hours=gap_h)
        msgs.append({"author": author, "name": who, "at": now.isoformat(timespec="minutes"), "body": body.format(**fmt)})

    first_gap = rng.uniform(*prof["slow"])
    opener = rng.choice(t["openers"])
    add("customer", name, opener, 0)

    # Effort comes from the scenario; the agent's habits add to it
    repeat_ask = effort >= 3 or rng.random() < prof["repeat_ask"]
    if effort == 1:
        add("agent", agent, _agent_msg(rng, agent, prof, first, t["fix"], first=True, last=True), first_gap)
        add("customer", name, rng.choice(["Perfect, thank you!", "Great, thanks for the quick help.", "Thanks, that's sorted."]), rng.uniform(0.5, 4))
        status = "solved"
    elif effort == 2:
        add("agent", agent, _agent_msg(rng, agent, prof, first, rng.choice(["Could you confirm which item this is about?", "Can you confirm the delivery postcode on the order?"]), first=True), first_gap)
        add("customer", name, rng.choice(["It's the one from the order I mentioned.", "Sure, it's 75201."]), rng.uniform(0.5, 3))
        add("agent", agent, _agent_msg(rng, agent, prof, first, t["fix"], last=True), rng.uniform(0.5, 3))
        status = "solved"
    elif effort == 3:
        ask = f"To look into this, could you send me {t['info']}?"
        add("agent", agent, _agent_msg(rng, agent, prof, first, ask, first=True), first_gap + rng.uniform(6, 20))
        add("customer", name, f"I already put that in my first message. Here it is again: {t['value']}.", rng.uniform(2, 8))
        add("agent", agent, _agent_msg(rng, agent, prof, first, t["fix"], last=True), rng.uniform(4, 18))
        status = "solved"
    elif effort == 4:
        add("agent", agent, _agent_msg(rng, agent, prof, first, "I'm going to pass this to our specialist team who handle this.", first=True), first_gap)
        add("customer", name, "Any update? It's been two days.", rng.uniform(40, 56))
        other = rng.choice([a for a in AGENTS if a != agent])
        add("agent", other, _agent_msg(rng, other, AGENTS[other], first, f"I've picked this up from my colleague. Could you please give me {t['info']}?"), rng.uniform(3, 10))
        add("customer", name, f"I already gave this in my first message. {t['value']}. This is really frustrating.", rng.uniform(1, 5))
        add("agent", other, _agent_msg(rng, other, AGENTS[other], first, t["fix"], last=True), rng.uniform(5, 20))
        status = "solved"
    else:
        add("agent", agent, _agent_msg(rng, agent, prof, first, f"Could you send me {t['info']}?", first=True), first_gap + rng.uniform(10, 24))
        add("customer", name, f"It's in my first message. {t['value']}. Please just fix it.", rng.uniform(1, 6))
        add("agent", agent, _agent_msg(rng, agent, prof, first, "I've escalated this to the relevant team, they'll be in touch."), rng.uniform(8, 30))
        add("customer", name, "Nobody has been in touch. This is the third time I'm writing. I've now called as well and was told to email.", rng.uniform(48, 80))
        other = rng.choice([a for a in AGENTS if a != agent])
        add("agent", other, _agent_msg(rng, other, AGENTS[other], first, f"Sorry for the wait. Can you confirm {t['info']} so I can check?"), rng.uniform(10, 30))
        add("customer", name, f"Unbelievable. {t['value']}. For the FOURTH time. If this isn't fixed today I'm disputing the charge and leaving a review.", rng.uniform(1, 4))
        status = "open"

    subject = rng.choice(t["subjects"])
    if topic == "howto":  # each how-to question has its own subject line (drawn after, so the random stream is unchanged)
        subject = t["subjects"][t["openers"].index(opener)]
    return {
        "id": tid,
        "subject": subject,
        "channel": rng.choice(["email", "email", "web_form", "chat"]),
        "created_at": created.isoformat(timespec="minutes"),
        "status": status,
        "assignee": agent,
        "requester": {"name": name, "email": email},
        "messages": msgs,
        "_design": {"effort": effort, "topic": topic, "drivers": DRIVERS_BY_EFFORT[effort], "repeat_ask": repeat_ask},
    }


def build(n: int = 100, seed: int = 11) -> list[dict]:
    rng = random.Random(seed)
    efforts = [1] * 25 + [2] * 25 + [3] * 20 + [4] * 18 + [5] * 12
    rng.shuffle(efforts)
    start = datetime(2026, 10, 26, 8, 0, tzinfo=timezone.utc)
    tickets = []
    for i, effort in enumerate(efforts[:n]):
        created = start + timedelta(hours=rng.uniform(0, 24 * 55))
        tickets.append(make_ticket(rng, 1001 + i, effort, created))
    return sorted(tickets, key=lambda t: t["created_at"])


def main() -> None:
    tickets = build()
    out = ROOT / "data"
    out.mkdir(exist_ok=True)
    public = [{k: v for k, v in t.items() if k != "_design"} for t in tickets]
    (out / "sample_tickets.json").write_text(json.dumps(public, indent=2, ensure_ascii=False))
    labelled = sorted(tickets, key=lambda t: t["id"])[:50]
    with open(out / "labels.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["ticket_id", "effort", "topic", "labelled_by", "note"])
        for t in labelled:
            d = t["_design"]
            w.writerow([t["id"], d["effort"], d["topic"], "scenario design", ", ".join(d["drivers"]) or "first-contact resolution"])
    print(f"wrote {len(public)} tickets and {len(labelled)} labels to {out}")


if __name__ == "__main__":
    main()
