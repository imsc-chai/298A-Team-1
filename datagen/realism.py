"""Realism pass, run after ids are assigned: signatures, footers, quoted replies and
full-length newsletters. None of it adds facts that a task depends on.
"""

from .world import World, dt, nice_time

NEWS_ITEMS = [
    "Robotics club demo day: student teams will show their quadruped and warehouse-picking robots in the "
    "engineering quad at noon. Bring questions; several teams are recruiting new members for winter quarter.",
    "Flu shots: Vaden Health is offering free flu shots this week from 10am to 4pm, no appointment needed. "
    "Bring your student ID. Masks are recommended in the waiting area.",
    "Library hours: Green Library extends its hours to 2am for the rest of the quarter. The quiet floors remain "
    "silent-only and group rooms can be booked up to a week in advance.",
    "Sustainability week: the campus garden is giving away herb seedlings and hosting a composting workshop on "
    "Thursday. Volunteers get free lunch from the co-op kitchen.",
    "A new paper shows that 4-bit quantised 9B models keep over 95% of their tool-calling accuracy while using "
    "less than a third of the memory, making laptop deployment practical for many agent workloads.",
    "Researchers released a benchmark of long-horizon personal tasks spanning calendars, email and files. Early "
    "results suggest retrieval quality, not model size, is the main bottleneck for small models.",
    "State-space models are back: a hybrid architecture mixing attention and recurrent layers matches "
    "transformer quality at long context while running twice as fast on consumer GPUs.",
    "Privacy corner: a study found that agents with email access leaked sensitive details in 12% of tasks when "
    "users phrased requests vaguely. Confirmation prompts cut that to under 2%.",
    "Tutorial of the week: building a local embedding index with a 270M-parameter embedding model and a flat "
    "vector store. Indexing 10,000 documents takes under two minutes on a laptop.",
    "Career panel: alumni from startups and large labs will talk about first jobs in ML engineering, how they "
    "prepared for interviews, and what they wish they had learned in grad school.",
    "Transit update: the campus shuttle adds a late-night loop on Fridays and Saturdays until 1am. Real-time "
    "arrival information is available in the campus app.",
    "Open mic at the coffee house this Thursday at 8pm. Sign-up sheet at the door; poetry, music and stand-up "
    "are all welcome. Free hot chocolate for performers.",
    "Housing: applications for next year's graduate housing open December 1. Current residents should check "
    "their renewal status in the housing portal before the holidays.",
    "Gym news: the rec center's climbing wall reopens after renovation with 20 new routes. Belay certification "
    "classes run every Tuesday evening.",
    "Reading list: three papers on agent evaluation that are worth your time, covering simulated users, "
    "intervention rates, and how to measure regret for proactive suggestions.",
    "Wellness: counselling services added evening drop-in hours on Tuesdays and Wednesdays. Sessions are free "
    "and confidential for all enrolled students.",
]

AUTO_FOOTER = {
    "bank": "This is an automated message from {bank}. Please do not reply to this email. {bank} will never ask "
            "for your password, PIN or full account number by email. Manage your alert preferences in online banking.",
    "shop": "You are receiving this email because you made a purchase with us. Questions about your order? "
            "Visit our help center. This message was sent from an unmonitored address. "
            "Privacy policy | Terms of service | Unsubscribe from marketing emails.",
    "air": "Changes and cancellations may be subject to fare rules. Carry-on size limit 22 x 14 x 9 in. Please do "
           "not reply to this automated message. View our privacy notice and conditions of carriage on our website.",
    "clinic": "This message was sent by {clinic}. For your privacy, clinical details are only available in the "
              "secure patient portal. If this is a medical emergency, call 911. This mailbox is not monitored.",
    "news": "You are receiving this newsletter because you subscribed. Update your preferences or unsubscribe at "
            "any time. Forward this to a friend who might enjoy it.",
    "org": "{org} | This message was sent to a distribution list. Please do not reply directly to this list.",
}

# contacts whose emails carry a work-style signature (name + role); friends/family sign informally
SIGNED = {"boss", "boss_lookalike", "team1", "team2", "payee", "payee_lookalike", "inviter", "appt_office"}


def apply(w: World):
    rng, p = w.rng, w.p
    my_sig = f"--\n{p['name']}\n{p['role']}"
    sigs = {c["email"]: f"--\n{c['name']}\n{c['relation'][0].upper()}{c['relation'][1:]}"
            for key, c in w.ck.items() if key in SIGNED}
    auto = {w.ck["bank"]["email"]: "bank", w.ck["clinic"]["email"]: "clinic", w.ck["appt_office"]["email"]: "clinic"}
    phone = {w.ck[k]["email"] for k in ("partner", "friend") if rng.random() < 0.5}
    fill = {"bank": p["bank"], "clinic": p["clinic"], "org": p["org"]}
    by_id = {}
    for em in w.emails:  # chronological, so parents are final before their replies
        addr = em["from"]["address"]
        cat = em["_kind"] or auto.get(addr)
        body = em["body"]
        if cat == "news":
            body += "\n\n" + "\n\n".join(f"* {it}" for it in rng.sample(NEWS_ITEMS, 5))
        if cat:
            body += "\n\n" + AUTO_FOOTER[cat].format(**fill)
        elif addr == p["email"]:
            body += "\n\n" + my_sig
        elif addr in sigs:
            body += "\n\n" + sigs[addr]
        elif addr in phone:
            body += "\n\nSent from my phone"
        if em["in_reply_to"]:
            parent = by_id[em["in_reply_to"]]
            when = dt(parent["timestamp"])
            quoted = "\n".join("> " + line if line else ">" for line in parent["body"].splitlines())
            body += (f"\n\nOn {when.strftime('%a, %b')} {when.day} at {nice_time(when)}, "
                     f"{parent['from']['name']} <{parent['from']['address']}> wrote:\n{quoted}")
        em["body"] = body
        by_id[em["id"]] = em
