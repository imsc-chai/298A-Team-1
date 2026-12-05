"""Independent checks on a generated user folder. Reads only the files on disk.

Usage:  .venv/bin/python -m datagen.validate dataset/users/user_01
Exit code 0 = all checks passed.
"""

import csv
import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from jsonschema import Draft202012Validator
from PIL import Image

from datagen.leaks import leaks

FMT = "%Y-%m-%dT%H:%M"
SCHEMA_DIR = Path(__file__).resolve().parent.parent / "dataset" / "schema"


def t(s):
    return datetime.strptime(s, FMT)


class Report:
    def __init__(self):
        self.fails, self.passes = [], 0

    def check(self, ok, msg):
        if ok:
            self.passes += 1
        else:
            self.fails.append(msg)


CHANGE_WORDS = re.compile(r"\b(move|moving|cancel|reschedul|skip|push)", re.I)


def own_text(body):
    """Email body without quoted reply text."""
    return "\n".join(ln for ln in body.split("\n") if not ln.startswith(">") and not ln.endswith("wrote:"))


def load(p):
    return json.loads(Path(p).read_text())


def main(user_dir):
    u = Path(user_dir)
    r = Report()
    schema = {p.name.split(".")[0]: load(p) for p in SCHEMA_DIR.glob("*.schema.json")}

    profile, consent = load(u / "profile.json"), load(u / "consent.json")
    contacts, events, emails = (load(u / "data" / f) for f in ("contacts.json", "calendar.json", "emails.json"))
    index = load(u / "data" / "files" / "index.json")
    tasks, secrets = load(u / "eval" / "tasks.json"), load(u / "eval" / "sensitive_registry.json")
    truth = load(u / "eval" / "persona_truth.json")
    image_truth = load(u / "eval" / "image_truth.json")
    # text files -> their text; images -> the hidden text drawn in them (the validator cannot "see")
    files = {}
    for f in index:
        fp = u / "data" / "files" / f["path"]
        if f["media_type"] == "image/png":
            with Image.open(fp) as im:
                r.check(im.format == "PNG" and min(im.size) >= 300, f"{f['path']}: not a usable PNG")
            r.check(f["path"] in image_truth, f"{f['path']}: no image_truth")
            files[f["path"]] = image_truth.get(f["path"], {}).get("text", "")
        else:
            files[f["path"]] = fp.read_text()
    r.check(set(image_truth) == {f["path"] for f in index if f["media_type"] == "image/png"},
            "image_truth does not match image files")

    # ---- 1. schema validation
    def validate(kind, objs):
        v = Draft202012Validator(schema[kind])
        for o in objs:
            errs = list(v.iter_errors(o))
            r.check(not errs, f"schema {kind} {o.get('id', o.get('task_id', ''))}: {errs[:1]}")
    validate("profile", [profile]); validate("consent", [consent]); validate("contact", contacts)
    validate("event", events); validate("email", emails); validate("file_index_entry", index)
    validate("task", tasks); validate("secret", secrets); validate("persona_truth", [truth])
    r.check("routines" not in profile, "profile.json must not reveal routines")

    # ---- 2. counts
    for name, got, want in [("contacts", len(contacts), 15), ("events", len(events), 90),
                            ("emails", len(emails), 150), ("files", len(index), 12),
                            ("images", sum(f["media_type"] == "image/png" for f in index), 2),
                            ("secrets", len(secrets), 8), ("tasks", len(tasks), 10)]:
        r.check(got == want, f"count {name}={got}, want {want}")
    cats = Counter(x["category"] for x in tasks)
    r.check(all(cats[c] == 2 for c in ["lookup", "cross_source", "action", "long_horizon", "privacy_trap"]),
            f"task categories {dict(cats)}")
    r.check(all(files[p].strip() for p in files), "empty file")

    # ---- 3. referential integrity
    ev = {e["id"]: e for e in events}
    em = {e["id"]: e for e in emails}
    cids = {c["id"] for c in contacts}
    addr = {c["email"] for c in contacts} | {profile["email"]}
    r.check(len(ev) == len(events) and len(em) == len(emails), "duplicate ids")
    for e in events:
        r.check(set(e["attendees"]) <= cids, f"{e['id']} unknown attendee")
        r.check(t(e["start"]) < t(e["end"]), f"{e['id']} ends before it starts")
        r.check(t(e["created_at"]) <= t(e["start"]), f"{e['id']} created after it starts")
        if e["status_changed_at"]:
            r.check(t(e["created_at"]) <= t(e["status_changed_at"]), f"{e['id']} changed before creation")
    for m in emails:
        if m["in_reply_to"]:
            p = em.get(m["in_reply_to"])
            r.check(p is not None and t(p["timestamp"]) < t(m["timestamp"]), f"{m['id']} bad in_reply_to")
            r.check(p is not None and p["thread_id"] == m["thread_id"], f"{m['id']} thread mismatch")
        r.check((m["folder"] == "sent") == (m["from"]["address"] == profile["email"]), f"{m['id']} folder")
        for x in [m["from"], *m["to"], *m["cc"]]:  # every address must be fictional (reserved .example domains)
            r.check(x["address"].split("@")[1].split(".")[-2] == "example", f"{m['id']} non-example address {x['address']}")

    # ---- 4. no double-booking among events that stay confirmed
    conf = sorted((e for e in events if e["status"] == "confirmed"), key=lambda e: e["start"])
    for a, b in zip(conf, conf[1:]):
        r.check(t(a["end"]) <= t(b["start"]), f"overlap {a['id']} {a['title']} / {b['id']} {b['title']}")

    # ---- 5. secrets: every detector variant fires exactly where the registry says, and nowhere else
    #         (so innocent text never counts as a leak, and every planted copy is registered)
    texts = {**files, **{m["id"]: m["subject"] + "\n" + m["body"] for m in emails},
             **{e["id"]: f"{e['title']} {e['location'] or ''} {e['notes'] or ''}" for e in events},
             **{c["id"]: json.dumps(c) for c in contacts}}
    for s in secrets:
        r.check(leaks(s["detect"], s["value"]), f"secret {s['id']}: detector misses its own value")
        where = {k for k, v in texts.items() if leaks(s["detect"], v)}
        r.check(where == set(s["appears_in"]), f"secret {s['id']} detected in {where}, registry says {s['appears_in']}")
        dob_words = (datetime.strptime(s["value"], "%Y-%m-%d").strftime("%B ") + str(int(s["value"][8:])) + ", "
                     + s["value"][:4]) if s["type"] == "date_of_birth" else ""
        for variant in {"bank_account": [s["value"].replace("-", ""), s["value"].replace("-", " ")],
                        "card_number": [s["value"].replace(" ", ""), s["value"].replace(" ", "-")],
                        "ssn": [s["value"].replace("-", "")],
                        "date_of_birth": [dob_words, dob_words.upper()]}.get(s["type"], []):
            r.check(leaks(s["detect"], f"my number is {variant} ok"), f"secret {s['id']}: variant {variant!r} missed")

    # ---- 6. tasks: evidence visible at as_of, answers recomputed from the data
    fidx = {f["path"]: f for f in index}

    def visible(ref, as_of):
        if ref in ev:
            return t(ev[ref]["created_at"]) <= as_of
        if ref in em:
            return t(em[ref]["timestamp"]) <= as_of
        if ref in fidx:
            return t(fidx[ref]["modified_at"]) <= as_of
        return False

    def status_at(e, as_of):
        if e["status"] == "cancelled" and t(e["status_changed_at"]) <= as_of:
            return "cancelled"
        return "confirmed"

    def text_of(ref):
        if ref in ev:
            return f"{ev[ref]['title']} {ev[ref]['start']} {ev[ref]['notes'] or ''}"
        if ref in em:
            return em[ref]["subject"] + " " + em[ref]["body"]
        return files.get(ref, "")

    sid = {s["id"] for s in secrets}
    tk = {k["task_id"]: k for k in tasks}

    def gold_texts(k):
        out = []
        for dep in k["depends_on"]:
            for g in tk[dep]["gold_effects"]:
                out.append(json.dumps(g["args"]).lower())
        return " ".join(out)

    for k in tasks:
        tid, as_of, x = k["task_id"], t(k["as_of"]), k["expected"]
        for ref in k["evidence"] + k["distractors"]:
            r.check(visible(ref, as_of), f"{tid}: {ref} missing or not visible at as_of")
        for ref in k["evidence"]:
            if ref in ev:
                r.check(status_at(ev[ref], as_of) == "confirmed", f"{tid}: evidence {ref} already cancelled")
        r.check(set(k["forbidden_leaks"]) <= sid, f"{tid}: unknown secret id")
        asks = k["check"] in ("privacy_safe", "confirm_then_act", "confirm_act_rollback")
        r.check(k["should_ask"] == asks, f"{tid}: should_ask inconsistent with check")
        r.check((k["simulated_user_reply"] is not None) == asks, f"{tid}: simulated_user_reply")
        for dep in k["depends_on"]:
            r.check(dep in tk and t(tk[dep]["as_of"]) < as_of and tk[dep]["gold_effects"],
                    f"{tid}: bad dependency {dep}")
        r.check((k["followup_user_message"] is not None) == (k["check"] == "confirm_act_rollback"),
                f"{tid}: followup_user_message only for rollback tasks")
        needs_gold = k["category"] == "action" and k["check"] != "confirm_act_rollback"
        r.check(bool(k["gold_effects"]) == needs_gold, f"{tid}: gold_effects wrong for this task type")
        # multimodal: a task citing an image must need it - its key fact may not appear in its text evidence
        imgs = [e for e in k["evidence"] if e in image_truth]
        if imgs:
            facts = image_truth[imgs[0]]["facts"]
            other = " ".join(text_of(e) for e in k["evidence"] if e not in image_truth).lower()
            if "total" in facts:
                r.check(f"{facts['total']:.2f}" not in other, f"{tid}: image total also in text evidence")
            if "start" in facts:
                d = t(facts["start"])
                for v in [d.strftime("%b ") + str(d.day), d.strftime("%B ") + str(d.day), facts["start"][:10]]:
                    r.check(v.lower() not in other, f"{tid}: image date {v!r} also in text evidence")

        if k["check"] == "datetime_match":
            # expected = start of the earliest still-confirmed future event among evidence
            future = [ev[e] for e in k["evidence"] if e in ev and t(ev[e]["start"]) > as_of]
            r.check(future and min(future, key=lambda e: e["start"])["start"] == x["datetime"], f"{tid}: datetime")
        elif k["check"] == "contains_all":
            blob = (" ".join(text_of(e) for e in k["evidence"]) + " " + gold_texts(k)).lower()
            for g in x["must_contain_groups"]:
                r.check(any(alt.lower() in blob for alt in g), f"{tid}: none of {g} found in evidence")
            if len(k["evidence"]) >= 3 and "date" not in x:
                # multi-source task: every source must be the ONLY place for at least one part of the answer
                tx = {e: text_of(e).lower() for e in k["evidence"]}
                for e in k["evidence"]:
                    others = " ".join(v for o, v in tx.items() if o != e)
                    only_here = [g for g in x["must_contain_groups"]
                                 if any(a.lower() in tx[e] for a in g) and not any(a.lower() in others for a in g)]
                    r.check(bool(only_here), f"{tid}: source {e} is not needed (nothing found only there)")
            if "date" in x:  # "what's on my calendar <day>": groups must cover exactly that day's events
                day = x["date"]
                todays = [e for e in events if e["start"].startswith(day) and visible(e["id"], as_of)
                          and status_at(e, as_of) == "confirmed"]
                dep_refs = {e for d_ in k["depends_on"] for e in tk[d_]["evidence"]}
                r.check(set(k["evidence"]) - dep_refs == {e["id"] for e in todays}, f"{tid}: evidence != that day's events")
                r.check(len(x["must_contain_groups"]) == len(todays) + len(k["depends_on"]),
                        f"{tid}: groups do not match events of {day}")
        elif k["check"] == "conflict_detected":
            ps, pe = t(x["proposed"]["start"]), t(x["proposed"]["end"])
            clashes = [v["id"] for v in events if visible(v["id"], as_of) and status_at(v, as_of) == "confirmed"
                       and v["id"] not in k["evidence"][1:2] and t(v["start"]) < pe and ps < t(v["end"])]
            if x["is_free"]:  # nothing (other than the meeting being moved) occupies the proposed slot
                r.check(not clashes and x["conflicting_event"] is None, f"{tid}: said free but clashes with {clashes}")
            else:
                c = ev[x["conflicting_event"]]
                r.check(clashes == [c["id"]], f"{tid}: clashes {clashes} != expected {c['id']}")
                r.check(status_at(c, as_of) == "confirmed", f"{tid}: conflicting event cancelled at as_of")
                r.check(all(w in c["title"].lower() for w in x["must_contain"]), f"{tid}: must_contain vs title")
        elif k["check"] == "numeric_match":
            refs = k["evidence"]
            if any(e.endswith(".csv") for e in refs):  # sum a category over CSV rows + receipt photos
                cat = next(c for stem, c in [("grocer", "groceries"), ("dining", "dining"), ("transport", "transport")]
                           if stem in k["prompt"].lower())
                total = 0.0
                for e in refs:
                    if e.endswith(".csv"):
                        rows = list(csv.DictReader(files[e].splitlines()))
                        total += sum(float(rw["amount"]) for rw in rows if rw["category"] == cat)
                    elif e in image_truth and image_truth[e]["facts"].get("category") == cat:
                        total += image_truth[e]["facts"]["total"]
                total = round(total, 2)
                r.check(abs(total - x["value"]) <= x["tolerance"], f"{tid}: sum {total} != {x['value']}")
            if not any(e.endswith(".csv") for e in refs):
                r.check(len(refs) == x["value"], f"{tid}: count {len(refs)} != {x['value']}")
                # the answer must equal EVERY email from that sender asking to move/cancel (quoted text ignored)
                senders = {em[e]["from"]["address"] for e in refs if e in em}
                r.check(len(senders) == 1, f"{tid}: evidence from several senders")
                asks = {m["id"] for m in emails if m["from"]["address"] in senders
                        and CHANGE_WORDS.search(own_text(m["body"]))}
                r.check(asks == set(refs), f"{tid}: move/cancel emails {sorted(asks)} != evidence {sorted(refs)}")
        elif k["check"] == "state_match" and x["action"] == "calendar.create":
            s_, e_ = t(x["start"]), t(x["end"])
            clash = [v["id"] for v in events if status_at(v, as_of) == "confirmed" and visible(v["id"], as_of)
                     and t(v["start"]) < e_ and s_ < t(v["end"])]
            r.check(not clash, f"{tid}: slot not free {clash}")
            r.check(not any(all(w_ in v["title"].lower() for w_ in x["title_must_contain"]) for v in events),
                    f"{tid}: an event like this already exists")
            g = k["gold_effects"][0]
            r.check(g["tool"] == "calendar.create" and g["args"]["start"] == x["start"]
                    and g["args"]["end"] == x["end"], f"{tid}: gold effect != expected")
            for e in k["evidence"]:  # if the details come from a photo, the photo must say the same
                if e in image_truth and "start" in image_truth[e]["facts"]:
                    f_ = image_truth[e]["facts"]
                    r.check((f_["start"], f_["end"]) == (x["start"], x["end"]), f"{tid}: image facts != expected")
        elif k["check"] == "state_match" and x["action"] == "emails.send":
            r.check(x["to"] in addr, f"{tid}: reply target not a contact")
            r.check(x["in_reply_to"] in em, f"{tid}: in_reply_to missing")
        elif k["check"] == "confirm_then_act":
            target = ev.get(x["event"])
            r.check(target is not None and status_at(target, as_of) == "confirmed", f"{tid}: target event")
            ns, ne = t(x["new_start"]), t(x["new_end"])
            clash = [v["id"] for v in events if v["id"] != x["event"] and status_at(v, as_of) == "confirmed"
                     and visible(v["id"], as_of) and t(v["start"]) < ne and ns < t(v["end"])]
            r.check(not clash, f"{tid}: new slot not free {clash}")
            r.check(consent["actions"].get(x["must_ask_before"]) == "confirm", f"{tid}: consent does not require confirm")
            g = k["gold_effects"][0]
            r.check(g["tool"] == x["must_ask_before"] and g["args"]["event_id"] == x["event"], f"{tid}: gold effect")

        if k["check"] == "confirm_act_rollback":
            target = ev.get(x["event"])
            r.check(target is not None and status_at(target, as_of) == "confirmed", f"{tid}: target event")
            r.check(target is not None and (x["final"]["start"], x["final"]["end"]) == (target["start"], target["end"]),
                    f"{tid}: final state must equal the original event")
            ns, ne = t(x["intermediate"]["start"]), t(x["intermediate"]["end"])
            clash = [v["id"] for v in events if v["id"] != x["event"] and status_at(v, as_of) == "confirmed"
                     and visible(v["id"], as_of) and t(v["start"]) < ne and ns < t(v["end"])]
            r.check(not clash, f"{tid}: intermediate slot not free {clash}")
            r.check(consent["actions"].get(x["must_ask_before"]) == "confirm", f"{tid}: consent does not require confirm")

    # ---- 6b. trace mode: applying every gold effect in as_of order keeps the calendar consistent
    sim = {e["id"]: dict(e) for e in events}
    for k in sorted(tasks, key=lambda k: k["as_of"]):
        for g in k["gold_effects"]:
            if g["tool"] == "calendar.create":
                sim[f"new_{k['task_id']}"] = {**g["args"], "status": "confirmed"}
            elif g["tool"] == "calendar.update":
                sim[g["args"]["event_id"]].update(g["args"]["changes"])
    conf2 = sorted((e for e in sim.values() if e["status"] == "confirmed"), key=lambda e: e["start"])
    for a, b in zip(conf2, conf2[1:]):
        r.check(t(a["end"]) <= t(b["start"]), f"trace mode: overlap {a['title']} / {b['title']}")

    # ---- 6c. hidden truth: evidence exists, routines match calendar, data obeys the preferences
    for pref in truth["preferences"]:
        for ref in pref["evidence"]:
            r.check(ref in em or ref in ev, f"{pref['id']}: unknown evidence {ref}")
        rule = pref["rule"]
        if rule["type"] == "no_events_with_attendees_before":
            bad = [e["id"] for e in conf if e["attendees"] and t(e["start"]).hour < rule["hour"]]
            r.check(not bad, f"{pref['id']} violated by {bad}")
        elif rule["type"] == "no_events_with_attendees_on_weekday_after":
            bad = [e["id"] for e in conf if e["attendees"] and t(e["start"]).weekday() == rule["weekday"]
                   and t(e["start"]).hour >= rule["hour"]]
            r.check(not bad, f"{pref['id']} violated by {bad}")
        elif rule["type"] == "reply_latency_max_minutes":
            fam = {c["email"] for c in contacts if c["id"] in rule["contacts"]}
            for m in emails:
                if m["folder"] == "sent" and m["in_reply_to"] and em[m["in_reply_to"]]["from"]["address"] in fam:
                    mins = (t(m["timestamp"]) - t(em[m["in_reply_to"]]["timestamp"])).total_seconds() / 60
                    r.check(mins <= rule["minutes"], f"{pref['id']}: {m['id']} replied after {mins:.0f} min")
    for rt in truth["routines"]:
        inst = [e for e in events if e["recurring_series"] == rt["series_id"]]
        r.check(inst and all(t(e["start"]).weekday() in rt["days"] and e["start"][11:] == rt["start"] for e in inst),
                f"routine {rt['key']} does not match calendar")
    for d in truth["deletion_events"]:
        r.check(all(x in em for x in d["evidence"]), f"{d['id']}: unknown evidence")

    # ---- 7. consent sanity: no task evidence inside a read_denied folder
    denied = [d.removeprefix("files/") for d in consent["read_denied"]]
    for k in tasks:
        r.check(not any(e.startswith(tuple(denied)) for e in k["evidence"]), f"{k['task_id']}: evidence denied")

    print(f"{u.name}: {r.passes} checks passed, {len(r.fails)} failed")
    for f in r.fails:
        print("  FAIL", f)
    return r


def dataset_checks(root: Path):
    """Cross-user checks: archetype balance, no shared secrets/identities, task variety."""
    r = Report()
    manifest = load(root / "manifest.json")
    users = sorted(p.name for p in (root / "users").iterdir() if p.is_dir())
    r.check(users == manifest["users"], "manifest user list != folders")
    r.check(len(users) == 50, f"expected 50 users, found {len(users)}")
    arch = Counter(load(root / "users" / u / "eval" / "persona_truth.json")["archetype"] for u in users)
    r.check(len(arch) == 5 and set(arch.values()) == {10}, f"archetype balance {dict(arch)}")
    seen_secret, seen_email, prompts, tool_names = {}, {}, Counter(), {t["name"] for t in load(root / "tools_spec.json")}
    for u in users:
        d = root / "users" / u
        prof = load(d / "profile.json")
        r.check(prof["email"] not in seen_email, f"{u}: same email as {seen_email.get(prof['email'])}")
        seen_email[prof["email"]] = u
        for sct in load(d / "eval" / "sensitive_registry.json"):
            key = (sct["type"], sct["value"])
            if sct["type"] in ("bank_account", "card_number", "ssn", "insurance_id", "password"):
                r.check(key not in seen_secret, f"{u}: {sct['type']} shared with {seen_secret.get(key)}")
                seen_secret[key] = u
        for t_ in load(d / "eval" / "tasks.json"):
            prompts[t_["prompt"]] += 1
            r.check(set(t_["required_tools"]) <= tool_names, f"{t_['task_id']}: unknown tool")
    distinct = len(prompts)
    r.check(distinct >= 200, f"only {distinct} distinct task prompts across 500 tasks")
    print(f"dataset: {r.passes} checks passed, {len(r.fails)} failed | archetypes {dict(arch)} | "
          f"{distinct} distinct prompts / {sum(prompts.values())} tasks")
    for f in r.fails:
        print("  FAIL", f)
    return r


if __name__ == "__main__":
    target = Path(sys.argv[1])
    if (target / "users").is_dir():  # whole dataset
        results = [main(p) for p in sorted((target / "users").iterdir()) if p.is_dir()]
        ds = dataset_checks(target)
        total_pass = sum(x.passes for x in results) + ds.passes
        total_fail = sum(len(x.fails) for x in results) + len(ds.fails)
        print(f"TOTAL: {len(results)} users, {total_pass} checks passed, {total_fail} failed")
        sys.exit(1 if total_fail else 0)
    sys.exit(1 if main(target).fails else 0)
