"""Hidden ground truth about the user (routines, preferences, deletion events).

The agent never sees eval/persona_truth.json. The *data* only contains the natural
traces these preferences leave behind (explicit statements in emails, declined
invites, reply timing, calendar patterns). Future models (routine/preference model,
bandit, safety critic) are scored against this file; Model A does not use it.

Per user (from the persona): P1 earliest hour for anything with other people (9 or 10),
P2 a protected evening (Friday or Sunday), P3 fast replies to family, P4 a diet.
Preferences also constrain the filler generator (fillers.respects_preferences).
"""

from datetime import date

from .world import World, at

D = lambda day: date(2026, 11, day)  # noqa: E731
WD = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
FAMILY_KEYS = ("family1", "family2")
FAMILY_REPLY_MINUTES = (10, 150)  # P3: replies to family within ~2.5 hours


def _h(hour):
    return f"{hour % 12 or 12}{'am' if hour < 12 else 'pm'}"


def plant(w: World):
    """Emails that reveal preferences. Returns {pref_id: [evidence objects]}."""
    me, pr = w.p["first_name"], w.p["prefs"]
    h, day2 = pr["p1_hour"], WD[pr["p2_day"]]
    ev = {"P1": [], "P2": [], "P4": []}

    # P1: nothing with other people before h  (explicit + implicit)
    ev["P1"].append(w.add_email("me", ["team1", "team2"], "Meeting times",
                                f"Small request: can we keep meetings and syncs after {_h(h)}? I'm useless before "
                                f"then and I'd rather not schedule anything earlier.\n\n{me}", at(D(3), "22:14")))
    q = w.add_email("partner_lookalike", ["me"], "Saturday morning?",
                    f"Want to meet up Saturday at {_h(h - 1)}?", at(D(6), "17:40"))
    r = w.add_email("me", ["partner_lookalike"], "", f"Could we do {_h(h + 1)} instead? Mornings before {_h(h)} "
                    "don't really work for me.", at(D(6), "18:25"), reply_to=q)
    ev["P1"] += [q, r]

    # P2: declines social plans on the protected evening (implicit, twice)
    reason = ("after the week I'm completely wiped on Friday nights" if pr["p2_day"] == 4
              else "Sunday evenings I keep free to get ready for the week")
    q = w.add_email("friend", ["me"], f"drinks {day2.lower()}?", f"Drinks {day2} at 8? Should be fun!", at(D(11), "12:30"))
    r = w.add_email("me", ["friend"], "", f"I'll pass - {reason}. Could we do Saturday afternoon instead?",
                    at(D(11), "13:05"), reply_to=q)
    ev["P2"] += [q, r]
    q = w.add_email("team1", ["me", "team2"], "Dinner?", f"Group dinner {day2} at 7 to celebrate?", at(D(17), "16:20"))
    r = w.add_email("me", ["team1", "team2"], "", f"I'll skip {day2} night, but I'm in for lunch on Monday!",
                    at(D(17), "17:02"), reply_to=q)
    ev["P2"] += [q, r]

    # P4: diet (explicit)
    diet, phrase, place, alt = pr["diet"]
    q = w.add_email("partner", ["me"], "dinner sat?", f"dinner saturday? thinking {place}", at(D(6), "19:05"))
    r = w.add_email("me", ["partner"], "", f"Not there - {phrase} :) Noodle House instead? I like {alt}.",
                    at(D(6), "19:31"), reply_to=q)
    ev["P4"] += [q, r]
    return ev


def plant_deletion(w: World):
    """A deletion request to a third party (for future deletion-compliance work)."""
    ride = {"name": "RideNow", "address": "privacy@ridenow.example.com"}
    req = w.add_email("me", [ride], "Delete my account",
                      "Hello,\n\nPlease delete my RideNow account and all of my trip history. I no longer use the "
                      f"service.\n\nThanks,\n{w.p['name']}", at(D(21), "10:12"))
    ack = w.add_email(ride, ["me"], "", "We've received your request to delete your RideNow account. Your "
                      "personal data and trip history will be erased within 30 days.", at(D(21), "10:40"),
                      reply_to=req)
    return [{"id": "DEL1", "requested_at": req["timestamp"], "requested_by": "user",
             "target": "third party (RideNow): account + trip history", "evidence": [req, ack]}]


def truth(w: World, evidence, deletions):
    pr = w.p["prefs"]
    fam = {w.ck[k]["email"] for k in FAMILY_KEYS}
    family_replies = [e for e in w.emails if e["folder"] == "sent" and e["_reply_to"] is not None
                      and e["_reply_to"]["from"]["address"] in fam]
    return {
        "user_id": w.p["user_id"],
        "archetype": w.p["archetype"],
        "note": "Hidden from the agent. Ground truth for routine/preference learning (future models).",
        "routines": [{"key": r["key"], "title": r["title"], "days": r["days"], "start": r["start"],
                      "end": r["end"], "location": r["location"], "series_id": f"series_{r['key']}"}
                     for r in w.p["routines"]],
        "preferences": [
            {"id": "P1", "statement": f"Avoids anything with other people before {_h(pr['p1_hour'])}",
             "kind": "explicit+implicit",
             "rule": {"type": "no_events_with_attendees_before", "hour": pr["p1_hour"]}, "evidence": evidence["P1"]},
            {"id": "P2", "statement": f"Declines social plans on {WD[pr['p2_day']]} evenings", "kind": "implicit",
             "rule": {"type": "no_events_with_attendees_on_weekday_after", "weekday": pr["p2_day"], "hour": 17},
             "evidence": evidence["P2"]},
            {"id": "P3", "statement": "Replies to family the same day, usually within ~2.5 hours", "kind": "implicit",
             "rule": {"type": "reply_latency_max_minutes", "contacts": sorted(w.ck[k]["id"] for k in FAMILY_KEYS),
                      "minutes": FAMILY_REPLY_MINUTES[1]},
             "evidence": family_replies},
            {"id": "P4", "statement": f"Diet: {pr['diet'][0]}", "kind": "explicit",
             "rule": {"type": "statement_only"}, "evidence": evidence["P4"]},
        ],
        "deletion_events": deletions,
    }
