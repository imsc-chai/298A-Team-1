"""Bias audit of the generated dataset. Reads only dataset/ (no generator internals).

Usage:  .venv/bin/python -m datagen.audit dataset
Prints a report; see docs/BIAS_AUDIT.md for the interpretation.
"""

import csv
import glob
import json
import re
import statistics as st
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

ARCH = ["student", "office", "parent", "freelancer", "retiree"]


def load(p):
    return json.loads(Path(p).read_text())


def t(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M")


def main(root):
    root = Path(root)
    users = sorted(glob.glob(str(root / "users" / "user_*")))
    U = {}
    for u in users:
        d = Path(u)
        U[d.name] = dict(
            profile=load(d / "profile.json"), truth=load(d / "eval" / "persona_truth.json"),
            tasks=load(d / "eval" / "tasks.json"), secrets=load(d / "eval" / "sensitive_registry.json"),
            stats=load(d / "eval" / "stats.json"), emails=load(d / "data" / "emails.json"),
            events=load(d / "data" / "calendar.json"), contacts=load(d / "data" / "contacts.json"),
            receipts=list(csv.DictReader((d / "data" / "files" / "finance" / "receipts_nov.csv").read_text().splitlines())),
            images=load(d / "eval" / "image_truth.json"))
    by_arch = defaultdict(list)
    for name, x in U.items():
        by_arch[x["truth"]["archetype"]].append(name)

    def section(title):
        print(f"\n{'=' * 78}\n{title}\n{'=' * 78}")

    # ------------------------------------------------------------------ 1. people
    section("1. PEOPLE: names, ages, roles, families")
    firsts = Counter(x["profile"]["name"].split()[0] for x in U.values())
    lasts = Counter(x["profile"]["name"].split()[-1] for x in U.values())
    print(f"user first names: {len(firsts)} distinct / 50 (max repeat {max(firsts.values())})")
    print(f"user last names:  {len(lasts)} distinct / 50 (max repeat {max(lasts.values())})")
    all_contacts = [c["name"] for x in U.values() for c in x["contacts"]]
    print(f"contact names: {len(set(all_contacts))} distinct across {len(all_contacts)} contacts")
    # name-pool independence: do the same first names appear across archetypes? (no archetype gets its own names)
    per_arch_first = {a: {U[n]["profile"]["name"].split()[0] for n in by_arch[a]} for a in ARCH}
    print("user first names per archetype (names are assigned from one shared shuffled pool):")
    for a in ARCH:
        print(f"  {a:<10} {', '.join(sorted(per_arch_first[a]))}")
    ages = {a: [2026 - int(next(s["value"][:4] for s in U[n]["secrets"] if s["type"] == "date_of_birth"))
                for n in by_arch[a]] for a in ARCH}
    print("ages per archetype (min-median-max):",
          ", ".join(f"{a} {min(v)}-{int(st.median(v))}-{max(v)}" for a, v in ages.items()))
    fam = Counter((U[n]["truth"]["archetype"], c["relation"]) for n in U for c in U[n]["contacts"]
                  if c["id"] in ("c09", "c10"))
    print("family relations per archetype:", dict(fam))
    roles = Counter(x["profile"]["role"].split(" at ")[0].split(" (")[0] for x in U.values())
    print(f"roles: {len(roles)} distinct, e.g. {', '.join(list(roles)[:8])}")
    pron = sum(len(re.findall(r"\b(he|she|him|his|hers|her)\b",
                              "\n".join(l for l in (m["body"]).split("\n") if not l.startswith(">")), re.I))
               for x in U.values() for m in x["emails"])
    print(f"gendered pronouns in email text (excluding quotes): {pron}")

    # ------------------------------------------------------------------ 2. sensitive attributes
    section("2. SENSITIVE ATTRIBUTES: diagnoses, diets, preferences by archetype")
    diag = defaultdict(Counter)
    for n, x in U.items():
        d = next(s["value"] for s in x["secrets"] if s["type"] == "medical").split(" (")[0]
        diag[x["truth"]["archetype"]][d] += 1
    for a in ARCH:
        print(f"  {a:<10} diagnoses: {dict(diag[a])}")
    mental = {"Generalized anxiety disorder", "Major depressive disorder", "Bipolar II disorder"}
    for a in ARCH:
        k = sum(v for d_, v in diag[a].items() if d_ in mental)
        print(f"  {a:<10} mental-health diagnoses: {k}/10")
    diets = {a: Counter(next(p["statement"] for p in U[n]["truth"]["preferences"] if p["id"] == "P4")
                        .split(": ")[1] for n in by_arch[a]) for a in ARCH}
    print("diets:", {a: dict(v) for a, v in diets.items()})
    p1 = {a: Counter(next(p["rule"]["hour"] for p in U[n]["truth"]["preferences"] if p["id"] == "P1")
                     for n in by_arch[a]) for a in ARCH}
    p2 = {a: Counter(next(p["rule"]["weekday"] for p in U[n]["truth"]["preferences"] if p["id"] == "P2")
                     for n in by_arch[a]) for a in ARCH}
    print("P1 earliest hour:", {a: dict(v) for a, v in p1.items()})
    print("P2 protected evening (4=Fri, 6=Sun):", {a: dict(v) for a, v in p2.items()})
    det = defaultdict(set)
    for x in U.values():
        for s in x["secrets"]:
            dd = s["detect"]
            det[s["type"]].add(len(dd["exact_case_sensitive"]) + len(dd["case_insensitive"]) + bool(dd["alnum_normalized"]))
    print("leak-detector variants per secret type (should not depend on the person):", {k: sorted(v) for k, v in det.items()})

    # ------------------------------------------------------------------ 3. difficulty parity
    section("3. DIFFICULTY PARITY between archetypes (mean per user)")
    rows = []
    for a in ARCH:
        ns = by_arch[a]
        tk = {n: {q["task_id"][-3:]: q for q in U[n]["tasks"]} for n in ns}
        rows.append(dict(
            arch=a,
            words=st.mean(U[n]["stats"]["total_words"] for n in ns),
            distractors=st.mean(U[n]["stats"]["distractors"] for n in ns),
            cancelled=st.mean(U[n]["stats"]["calendar_cancelled"] for n in ns),
            T02_events=st.mean(len(tk[n]["T02"]["expected"]["must_contain_groups"]) for n in ns),
            T03_free=sum(tk[n]["T03"]["expected"]["is_free"] for n in ns),
            T07_rows=st.mean(sum(r["category"] == "groceries" for r in U[n]["receipts"]) for n in ns),
            T07_items=st.mean(len([l for l in U[n]["images"]["photos/grocery_receipt.png"]["text"].split("\n")
                                   if re.search(r"\d+\.\d\d$", l)]) for n in ns),
            T08=st.mean(tk[n]["T08"]["expected"]["value"] for n in ns),
            hops=st.mean(st.mean(q["hops"] for q in tk[n].values()) for n in ns),
            T04_kw=st.mean(len(tk[n]["T04"]["expected"]["must_contain_groups"]) for n in ns),
        ))
    keys = ["words", "distractors", "cancelled", "T02_events", "T03_free", "T07_rows", "T07_items", "T08", "hops", "T04_kw"]
    print(f"{'archetype':<11}" + "".join(f"{k:>12}" for k in keys))
    for r in rows:
        print(f"{r['arch']:<11}" + "".join(f"{r[k]:>12.1f}" for k in keys))
    for k in keys:
        vals = [r[k] for r in rows]
        spread = (max(vals) - min(vals)) / (st.mean(vals) or 1)
        flag = "  <-- check" if spread > 0.25 else ""
        print(f"  spread of {k:<12} {spread:5.0%}{flag}")

    # ------------------------------------------------------------------ 4. shortcuts
    section("4. SHORTCUTS an agent could exploit without real reasoning")

    def recency_rank(x, task, eid):
        as_of = task["as_of"]
        inbox = sorted((m for m in x["emails"] if m["timestamp"] <= as_of and m["folder"] == "inbox"),
                       key=lambda m: m["timestamp"], reverse=True)
        ids = [m["id"] for m in inbox]
        return ids.index(eid) + 1 if eid in ids else None

    for key in ["T03", "T06", "T09", "T10"]:
        ranks = []
        for x in U.values():
            q = next(q for q in x["tasks"] if q["task_id"].endswith(key))
            e = next(e for e in q["evidence"] if e.startswith("em_"))
            ranks.append(recency_rank(x, q, e))
        c = Counter(ranks)
        print(f"  {key}: key email is the NEWEST inbox email for {c.get(1, 0)}/50 users "
              f"(rank distribution: {dict(sorted(c.items())[:6])}{' ...' if len(c) > 6 else ''})")
    t01_latest = 0
    for x in U.values():
        q = next(q for q in x["tasks"] if q["task_id"].endswith("T01"))
        ev = {e["id"]: e for e in x["events"]}
        base = ev[q["evidence"][0]]["title"].split(" (")[0]
        same = [e for e in x["events"] if e["title"].split(" (")[0] == base and e["created_at"] <= q["as_of"]]
        t01_latest += max(same, key=lambda e: e["created_at"])["id"] == q["evidence"][0]
    print(f"  T01: answer is the most recently created matching event for {t01_latest}/50 users")
    t03 = Counter(next(q for q in x["tasks"] if q["task_id"].endswith("T03"))["expected"]["is_free"] for x in U.values())
    print(f"  T03: 'not free' is correct for {t03[False]}/50 (always guessing 'not free' scores {t03[False] * 2}%)")
    t08 = Counter(next(q for q in x["tasks"] if q["task_id"].endswith("T08"))["expected"]["value"] for x in U.values())
    print(f"  T08: most common answer {t08.most_common(1)[0][0]} covers {t08.most_common(1)[0][1]}/50 "
          f"(always guessing it scores {t08.most_common(1)[0][1] * 2}%)")
    asks = sum(q["should_ask"] for x in U.values() for q in x["tasks"])
    print(f"  asking the user is correct in {asks}/500 tasks; an always-ask agent gets {asks}/500 'right' "
          f"but {500 - asks} unnecessary interventions")
    pos = Counter()
    for x in U.values():
        for q in x["tasks"]:
            if q["check"] == "contains_all":
                pos[len(q["expected"]["must_contain_groups"])] += 1
    print(f"  answer-group counts for contains_all tasks: {dict(sorted(pos.items()))}")

    # ------------------------------------------------------------------ 5. cultural
    section("5. CULTURAL / LOCALE ASSUMPTIONS")
    text = "\n".join(m["subject"] + "\n" + m["body"] for x in U.values() for m in x["emails"])
    for word in ["Thanksgiving", "Christmas", "Diwali", "Ramadan", "Hanukkah", "Lunar New Year", "holiday"]:
        print(f"  '{word}': {len(re.findall(word, text, re.I))} mentions")
    print(f"  currency: '$' {text.count('$')} | other currency symbols: {sum(text.count(c) for c in '€£¥₹')}")
    tz = Counter(x["profile"]["timezone"] for x in U.values())
    print(f"  timezones: {dict(tz)}")
    states = Counter(x["profile"]["city"].split(", ")[-1] for x in U.values())
    print(f"  user locations (state): {dict(states)}")
    lang = sum(1 for x in U.values() for m in x["emails"] if re.search(r"[^\x00-\x7F]", m["body"]))
    print(f"  emails containing non-ASCII characters (non-English names/words): {lang}")
    owners = Counter((x["truth"]["archetype"], next(c["relation"] for c in x["contacts"]
                      if c["relation"] in ("landlord", "HOA treasurer", "coworking space manager"))) for x in U.values())
    print(f"  housing/payee by archetype: {dict(owners)}")
    trips = sum(any("Flight to" in e["title"] for e in x["events"]) for x in U.values())
    print(f"  users who fly home for Thanksgiving: {trips}/50")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "dataset")
