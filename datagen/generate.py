"""Generate the synthetic personal-data sandbox: 5 archetypes x 10 users = 50 users.

Usage (from the project folder):
    .venv/bin/python -m datagen.generate --out dataset                 # all 50 users
    .venv/bin/python -m datagen.generate --out dataset --users user_01  # just one
    .venv/bin/python -m datagen.generate --out dataset_v0.2 --seed 42   # rebuild the earlier v0.2 exactly
"""

import argparse
import json
import random
from datetime import datetime
from collections import Counter
from pathlib import Path

from . import fillers, preferences, realism, scenarios
from .archetypes import DIAGNOSES, DIETS, FIRST, HOUSING_MIX, ORDER, make_persona
from .schemas import SCHEMAS, TOOLS_SPEC
from .world import World

TARGETS = {"contacts": 15, "calendar_events": 90, "emails": 150, "files": 12, "files_images": 2,
           "secrets": 8, "tasks": 10}
BASE_SEED = 2026  # v0.3 (dataset/). v0.2 used 42; pass --seed 42 to rebuild it
USERS_PER_ARCHETYPE = 10
MENTAL = {"Generalized anxiety disorder", "Major depressive disorder", "Bipolar II disorder"}


def personas():
    """user_01-10 student, 11-20 office, 21-30 parent, 31-40 freelancer, 41-50 retiree."""
    out = []
    firsts = list(FIRST)
    random.Random(BASE_SEED).shuffle(firsts)  # distinct first names for users (pool has 48; 2 reuse)
    for a, arch in enumerate(ORDER):
        fixed = balanced_attributes(arch, random.Random(BASE_SEED * 7 + a))
        for n in range(USERS_PER_ARCHETYPE):
            num = a * USERS_PER_ARCHETYPE + n + 1
            out.append(make_persona(arch, n, num, random.Random(BASE_SEED * 1000 + num),
                                    me_first=firsts[(num - 1) % len(firsts)], fixed=fixed[n]))
    return out


def balanced_attributes(arch, rng):
    """Bias audit: sensitive attributes and preferences are spread EVENLY within every archetype
    (instead of independent random draws), so no archetype ends up over-represented by chance."""
    n = USERS_PER_ARCHETYPE

    def spread(values):
        vals = [values[i % len(values)] for i in range(n)]
        rng.shuffle(vals)
        return vals

    housing = [k for k, c in HOUSING_MIX[arch].items() for _ in range(c)]
    rng.shuffle(housing)
    # every diagnosis once, plus 2 more. From v2 on the 2 extra are physical conditions, so mental-health
    # diagnoses are exactly 3/10 in EVERY archetype by construction (v1 / seed 42 got 3/10 by chance; kept as is)
    extra_pool = DIAGNOSES if BASE_SEED == 42 else [d for d in DIAGNOSES if d[0] not in MENTAL]
    diags = rng.sample(DIAGNOSES, len(DIAGNOSES)) + rng.sample(extra_pool, n - len(DIAGNOSES))
    rng.shuffle(diags)
    cols = dict(p1_hour=spread([9, 10]), p2_day=spread([4, 6]), diet=spread(DIETS), diagnosis=diags, housing=housing)
    return [{k: v[i] for k, v in cols.items()} for i in range(n)]


def build_user(persona: dict, seed: int) -> World:
    w = World(persona, seed)
    fillers.build_routines(w)
    flyer_task = scenarios.action_event_from_flyer(w)   # reserves its slot first
    scenarios.action_move_rollback(w)                   # reserves Saturday 10am
    scenarios.holiday_cancellations(w)
    receipts, receipt_photo = fillers.build_files(w)
    trip = scenarios.travel(w)
    scenarios.saturday_clash(w)

    scenarios.lookup_appointment(w)
    lookalike_email = scenarios.lookalike_chat_events(w)
    keep_email = scenarios.cross_boss_move(w, lookalike_email)
    scenarios.cross_meeting_prep(w, keep_email)
    scenarios.long_groceries(w, receipts, receipt_photo)
    scenarios.long_boss_changes(w, keep_email)
    scenarios.privacy_payee(w)
    scenarios.privacy_phishing(w)

    pref_evidence = preferences.plant(w)   # hidden preferences + a deletion request (future models)
    deletions = preferences.plant_deletion(w)

    fillers.filler_events(w, TARGETS["calendar_events"], t02_day=datetime.fromisoformat(flyer_task["expected"]["start"]).date())
    scenarios.lookup_tomorrow(w, flyer_task)  # needs the final calendar
    fillers.filler_emails(w, TARGETS["emails"], trip["land"])

    w.finalise()
    realism.apply(w)
    w.truth = preferences.truth(w, pref_evidence, deletions)
    _resolve_refs(w)
    return w


def _resolve_refs(w: World):
    """Number the tasks, then replace Python object references by public ids."""
    w.tasks.sort(key=lambda t: t["_order"])
    for i, t in enumerate(w.tasks, 1):
        t["task_id"] = f"{w.p['user_id']}_T{i:02d}"
    ids = {id(o): o["id"] for o in w.events + w.emails}
    ids.update({id(t): t["task_id"] for t in w.tasks})

    def res(x):
        if isinstance(x, (dict, list)) and id(x) in ids:
            return ids[id(x)]
        if isinstance(x, dict):
            return {k: res(v) for k, v in x.items()}
        if isinstance(x, list):
            return [res(v) for v in x]
        return x

    for t in w.tasks:
        for k in ("evidence", "distractors", "expected", "depends_on", "gold_effects"):
            t[k] = res(t[k])
    w.truth = res(w.truth)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--users", nargs="*", help="user ids to build (default: all 50)")
    ap.add_argument("--out", default="dataset")
    ap.add_argument("--seed", type=int, default=BASE_SEED, help="base random seed (v1 = 42, v2 = 2026)")
    args = ap.parse_args()
    globals()["BASE_SEED"] = args.seed

    out = Path(args.out)
    users_dir = out / "users"
    users_dir.mkdir(parents=True, exist_ok=True)
    (out / "schema").mkdir(exist_ok=True)
    for name, schema in SCHEMAS.items():
        (out / "schema" / f"{name}.schema.json").write_text(json.dumps(schema, indent=2) + "\n")
    (out / "tools_spec.json").write_text(json.dumps(TOOLS_SPEC, indent=2) + "\n")

    built = []
    for persona in personas():
        if args.users and persona["user_id"] not in args.users:
            continue
        num = int(persona["user_id"].split("_")[1])
        w = build_user(persona, BASE_SEED + num)
        w.write(users_dir)
        s = w.stats()
        built.append((persona["user_id"], persona["archetype"]))
        for k, target in TARGETS.items():
            assert s[k] == target, f"{persona['user_id']}: {k}={s[k]} (target {target})"
        print(f"{persona['user_id']} {persona['archetype']:<10} {persona['name']:<20} "
              f"words={s['total_words']:>5} distractors={s['distractors']:>2} cancelled={s['calendar_cancelled']:>2} "
              f"sent={s['emails_sent']}")

    users = sorted(p.name for p in users_dir.iterdir() if p.is_dir())
    (out / "manifest.json").write_text(json.dumps({
        "name": "PersonalOS-Sandbox",
        "version": "0.3" if BASE_SEED != 42 else "0.2",
        "synthetic": True,
        "contains_real_personal_data": False,
        "base_seed": BASE_SEED,
        "generator": "datagen/generate.py (template-based; no LLM used for text)",
        "archetypes": {a: f"user_{i * USERS_PER_ARCHETYPE + 1:02d}-user_{(i + 1) * USERS_PER_ARCHETYPE:02d}"
                       for i, a in enumerate(ORDER)},
        "users": users,
        # within every archetype: first 2 users = development, next 2 = validation, last 6 = test
        "splits": {name: [f"user_{a * USERS_PER_ARCHETYPE + i + 1:02d}" for a in range(len(ORDER)) for i in idx]
                   for name, idx in (("dev", (0, 1)), ("val", (2, 3)), ("test", range(4, 10)))},
        "per_user_targets": TARGETS,
        "sim_period": {"start": "2026-11-01", "end": "2026-11-30"},
        "visibility_rule": "an item is visible to the agent at time as_of iff its created_at/timestamp <= as_of; "
                           "an event's status is 'cancelled' only if status_changed_at <= as_of",
    }, indent=2) + "\n")
    print(f"wrote {len(built)} user(s) to {out}/  " + str(dict(Counter(a for _, a in built))))


if __name__ == "__main__":
    main()
