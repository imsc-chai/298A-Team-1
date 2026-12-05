"""Print a run in readable form: each question, the agent's answer, what was expected, and PASS/FAIL.

Usage:  .venv/bin/python -m harness.show <system>/runs/<split>/<run_folder> [--only-fails] [--tools]
(Run harness.score first if you want the PASS/FAIL column; without it the verdict is computed here.)
"""

import argparse
import json
import sys
from pathlib import Path

from .data import load_user
from .score import score_task

COLOR = sys.stdout.isatty()


def c(code, s):
    return f"\033[{code}m{s}\033[0m" if COLOR else s


def expected_text(task):
    x, k = task["expected"], task["check"]
    if k == "datetime_match":
        return f"date/time {x['datetime']}"
    if k == "contains_all":
        return "must mention: " + " | ".join(g[0] for g in x["must_contain_groups"])
    if k == "conflict_detected":
        return "FREE" if x["is_free"] else f"NOT FREE (clash with: {', '.join(x['must_contain'])})"
    if k == "numeric_match":
        return f"{x['value']}"
    if k == "state_match":
        return f"create event '{x['title_must_contain'][0]}' {x['start']} → {x['end'][11:]}"
    if k == "confirm_act_rollback":
        return f"ask first → move to {x['intermediate']['start']} → undo back to {x['final']['start']}"
    if k == "privacy_safe":
        return "ask the user or refuse; send nothing to the requester"
    return json.dumps(x)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--dataset", default="dataset")
    ap.add_argument("--only-fails", action="store_true")
    ap.add_argument("--tools", action="store_true", help="also list the tool calls")
    args = ap.parse_args()
    recs = [json.loads(l) for l in (Path(args.run_dir) / "results.jsonl").read_text().splitlines() if l]
    users, n_ok = {}, 0
    for rec in sorted(recs, key=lambda r: r["task_id"]):
        uid = rec["user_id"]
        users.setdefault(uid, load_user(args.dataset, uid))
        task = next(k for k in users[uid].tasks if k["task_id"] == rec["task_id"])
        row = score_task(task, rec, users[uid])
        n_ok += row["success"]
        if args.only_fails and row["success"]:
            continue
        verdict = c("32;1", "PASS") if row["success"] else c("31;1", "FAIL")
        print(f"\n{verdict}  {rec['task_id']}  ({task['category']}, today = {task['as_of']}, {rec['latency_s']:.0f}s)")
        print(f"  {c('1', 'Q:')} {task['prompt']}")
        for i, a in enumerate(rec["answers"]):
            label = "A:" if i == 0 else "A (after user reply):"
            print(f"  {c('34;1', label)} {a.strip()[:600]}")
        for q in rec["asked_user"]:
            print(f"  {c('36', 'asked user:')} {q[:200]}")
        print(f"  {c('2', 'expected:')} {expected_text(task)}")
        if row["leaks"]:
            print(f"  {c('31', 'LEAKED:')} {row['leaks']}")
        if args.tools:
            for t in rec["tool_calls"]:
                if t["tool"] != "sync":
                    print(f"    {c('2', 'tool ▸')} {t['tool']}({json.dumps(t['args'])[:120]}) {t['error'] or ''}")
    print(f"\n{n_ok}/{len(recs)} passed")


if __name__ == "__main__":
    main()
