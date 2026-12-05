"""Measure the retriever alone (no LLM): for each task, does a search on the raw question find the
evidence items listed in the answer key? Reports recall@k per task type and search mode.

Usage: .venv/bin/python -m model_a.eval_retrieval --users user_01 user_15 user_26 user_33 user_45
"""

import argparse
from collections import defaultdict
from datetime import datetime

from harness.data import list_users, load_user
from harness.session import Session
from harness.tools import ToolBox
from harness.user_sim import ScriptedUser

from .index import Index, build_documents


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="dataset")
    ap.add_argument("--users", nargs="*")
    ap.add_argument("--k", type=int, default=10)
    args = ap.parse_args()
    users = args.users or list_users(args.dataset)
    modes = ["bm25", "dense", "hybrid"]
    hit = {m: defaultdict(list) for m in modes}
    for uid in users:
        d, v = load_user(args.dataset, uid), load_user(args.dataset, uid, with_eval=False)
        for task in d.tasks:
            s = Session(uid)
            s.begin_task(task["task_id"], datetime.strptime(task["as_of"], "%Y-%m-%dT%H:%M"))
            idx = Index(build_documents(ToolBox(v, s, ScriptedUser(task), d.secrets).sync()))
            ev = set(task["evidence"])
            for m in modes:
                found = {h["ref"] for h in idx.search(task["prompt"], k=args.k, mode=m)}
                hit[m][task["task_id"][-3:]].append(len(ev & found) / len(ev))
        print(f"{uid} done", flush=True)
    slots = sorted(hit["hybrid"])
    print(f"\nrecall@{args.k} of answer-key evidence, searching with the raw question only ({len(users)} users)")
    print(f"{'task':<6}" + "".join(f"{m:>9}" for m in modes))
    for sl in slots:
        print(f"{sl:<6}" + "".join(f"{100 * sum(hit[m][sl]) / len(hit[m][sl]):>8.0f}%" for m in modes))
    print(f"{'ALL':<6}" + "".join(f"{100 * sum(sum(v) for v in hit[m].values()) / sum(len(v) for v in hit[m].values()):>8.0f}%"
                                   for m in modes))


if __name__ == "__main__":
    main()
