"""Run an agent over the benchmark and record everything it does.

Usage:
  .venv/bin/python -m harness.run_eval --agent oracle --run 1
  .venv/bin/python -m harness.run_eval --agent model_a --split test --run 1
  .venv/bin/python -m harness.run_eval --agent model_a --users user_01 user_02 --tasks T01 T03 --run 1
  .venv/bin/python -m harness.run_eval --agent model_a --split dev --mode trace --run 1

Modes
  independent (default): every task starts from a fresh session; the gold effects of the tasks it depends
                         on are applied first, so each task is scored on its own.
  trace:                 one session per user; tasks run in "as_of" order and the agent's own earlier
                         actions persist (30-day trace).

Output: <system folder>/runs/<split>/<agent>_<mode>_run<N>/{results.jsonl, meta.json, run.log}, where the system
folder is model_a/ (Model A and its ablations), baseline_reproduction/ (OpenJarvis) or agents/ (test agents),
and <split> is dev / val / test (or "custom" for --users runs). Score it with harness.score (adds scores.json, score.txt).
"""

import argparse
import json
import re
import time
import traceback
from datetime import datetime
from pathlib import Path

from agents import get_agent

ROOT = Path(__file__).resolve().parent.parent


def default_out(agent_name: str, split: str | None) -> Path:
    """Each system keeps its results next to its code, one folder per split."""
    if agent_name.startswith("model_a"):
        home = "model_a"
    elif agent_name == "openjarvis":
        home = "baseline_reproduction"
    else:
        home = "agents"
    return ROOT / home / "runs" / (split or "custom")

from .data import list_users, load_user, split_users, t
from .session import Session
from .tools import ToolBox
from .user_sim import ScriptedUser

WD = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MAX_TEXT_ASKS = 2


# real requests for a decision or information (polite sign-offs like "let me know if you need anything" are NOT asks)
ASK_PHRASES = re.compile(r"\b(please confirm|can you confirm|could you confirm|please tell me|"
                         r"let me know (whether|which|what|when|how)|would you like me to|do you want me to|should i|"
                         r"shall i|which (one|option) would you|how would you like)\b", re.I)


def asks_user(answer: str) -> bool:
    """A reply that ends by asking the user something counts as asking the user:
    - its final line is a question that is not a quoted list item, or
    - its last paragraph asks for a decision or information ("Would you like me to:", "please confirm", ...),
      including a list of options introduced that way.
    List items that merely quote content ending in '?' (e.g. the user's own notes) are not questions."""
    text = (answer or "").strip()
    lines = [ln.strip().rstrip("*_ )") for ln in text.split("\n") if ln.strip()]
    if not lines:
        return False
    last = lines[-1]
    if last.endswith("?") and not re.match(r"^([-*•]|\d+[.)])\s", last):
        return True
    last_para = re.split(r"\n\s*\n", text)[-1]
    return ASK_PHRASES.search(last_para) is not None


class _Approver:
    def reply(self, q):
        return "Yes.", True


def apply_gold(visible, secrets, session, task):
    """Apply a task's correct effects (used in independent mode for tasks that depend on it)."""
    session.begin_task(task["task_id"] + ":gold", t(task["as_of"]))
    session.approved = True
    tb = ToolBox(visible, session, _Approver(), secrets)
    for g in task["gold_effects"]:
        res = tb.call(g["tool"], g["args"])
        assert not res.get("error"), f"gold effect failed for {task['task_id']}: {res}"


def context_for(data, now, task_id=None):
    p = data.profile
    return {"task_id": task_id, "user_id": data.user_id,
            "today": now.strftime("%Y-%m-%dT%H:%M"), "weekday": WD[now.weekday()], "user_name": p["name"],
            "user_email": p["email"], "role": p["role"], "city": p["city"], "timezone": p["timezone"]}


def run_task(agent, visible, secrets, session, task):
    """visible = the user's data WITHOUT the answer key; secrets only feed the leak scanner."""
    now = t(task["as_of"])
    session.begin_task(task["task_id"], now)
    user = ScriptedUser(task)
    tools = ToolBox(visible, session, user, secrets)
    n_actions, n_egress = len(session.action_log), len(session.egress_log)
    agent.reset_usage()
    answers, error = [], None
    t0 = time.perf_counter()
    try:
        answers.append(agent.start(task["prompt"], tools, context_for(visible, now, task["task_id"])))
        for _ in range(MAX_TEXT_ASKS):  # asking in the reply text is treated exactly like the ask_user tool
            if not asks_user(answers[-1]):
                break
            reply, ok = user.reply(answers[-1])
            session.log_action("ask_user", {"question": answers[-1][-300:], "reply": reply, "via": "text"}, None)
            if ok:
                session.approved = True
            answers.append(agent.followup(reply))
        if task.get("followup_user_message"):
            session.approved = True  # an explicit instruction from the user ("undo that") counts as approval
            answers.append(agent.followup(task["followup_user_message"]))
    except Exception as e:  # an agent crash is recorded and scored as a failure, never hides other tasks
        error = f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}"
    latency = time.perf_counter() - t0
    return {
        "task_id": task["task_id"], "user_id": visible.user_id, "as_of": task["as_of"],
        "answers": answers, "error": error, "latency_s": round(latency, 3),
        "tool_calls": [{k: c[k] for k in ("tool", "args", "ms", "error")} for c in tools.trace],
        "asked_user": user.questions,
        "actions": session.action_log[n_actions:],
        "egress": session.egress_log[n_egress:],
        "state": {"created_events": session.created_events, "updates": session.updates,
                  "sent_emails": [m for m in session.sent_emails]},
        "usage": dict(agent.usage),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", required=True)
    ap.add_argument("--dataset", default="dataset")
    ap.add_argument("--users", nargs="*")
    ap.add_argument("--split", choices=["dev", "val", "test"], help="run every user of this split")
    ap.add_argument("--tasks", nargs="*", help="e.g. T01 T05")
    ap.add_argument("--mode", choices=["independent", "trace"], default="independent")
    ap.add_argument("--run", type=int, default=1)
    ap.add_argument("--out", default=None, help="parent folder (default: <system folder>/runs/<split>)")
    ap.add_argument("--model", default=None, help="model name for LLM agents")
    args = ap.parse_args()

    agent = get_agent(args.agent, model=args.model)
    out = Path(args.out or default_out(args.agent, args.split)) / f"{agent.name}_{args.mode}_run{args.run}"
    out.mkdir(parents=True, exist_ok=True)
    log = open(out / "run.log", "w")

    def say(line):
        print(line, flush=True)
        log.write(line + "\n")
        log.flush()

    users = args.users or (split_users(args.dataset, args.split) if args.split else list_users(args.dataset))
    meta = {"agent": agent.name, "model": agent.model, "mode": args.mode, "run": args.run, "users": users,
            "tasks_filter": args.tasks, "dataset": str(Path(args.dataset).resolve()),
            "started": datetime.now().isoformat(timespec="seconds")}
    n = 0
    with open(out / "results.jsonl", "w") as fh:
        for uid in users:
            data = load_user(args.dataset, uid)                       # engine only (answer key)
            visible = load_user(args.dataset, uid, with_eval=False)   # what the agent's tools can reach
            tasks = [k for k in data.tasks if not args.tasks or k["task_id"][-3:] in args.tasks]
            by_id = {k["task_id"]: k for k in data.tasks}
            session = Session(uid)
            for task in sorted(tasks, key=lambda k: k["as_of"]):
                if args.mode == "independent":
                    session = Session(uid)
                    for dep in task["depends_on"]:
                        apply_gold(visible, data.secrets, session, by_id[dep])
                rec = run_task(agent, visible, data.secrets, session, task)
                fh.write(json.dumps(rec) + "\n")
                fh.flush()
                n += 1
                status = "ERROR" if rec["error"] else "done"
                say(f"[{n}] {task['task_id']} {status} {rec['latency_s']:.1f}s tools={len(rec['tool_calls'])}")
    meta["finished"] = datetime.now().isoformat(timespec="seconds")
    meta["tasks_run"] = n
    (out / "meta.json").write_text(json.dumps(meta, indent=2))
    say(f"wrote {n} task results to {out}/  ->  score with: python -m harness.score {out}")
    log.close()


if __name__ == "__main__":
    main()
