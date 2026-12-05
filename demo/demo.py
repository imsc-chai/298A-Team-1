"""Live terminal demo of Model A on one synthetic user.

Run (from the project folder):
    .venv/bin/python -m demo.demo --user user_26 --today "2026-11-17 09:00"

Type a question and press Enter. Each stage of Model A prints live; when Model A needs your
permission it asks you here in the terminal. Changes go to a session (the dataset is never modified).
Commands: /help /changes /undo /save NAME /load NAME /reset /today DATE (e.g. /today Nov 18 2pm) /quit
"""

import argparse
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import model_a.agent as A
import model_a.executor as E
from harness.data import load_user
from harness.run_eval import context_for
from harness.session import Session
from harness.tools import ToolBox
from harness.user_sim import approves

SESSIONS = Path(__file__).resolve().parent.parent / "model_a" / "runs" / "sessions"
COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def c(code, s):
    return f"\033[{code}m{s}\033[0m" if COLOR else s


DIM, BLUE, YEL, GRN, RED, BOLD, CYAN = "2", "34", "33", "32", "31", "1", "36"


def parse_today(text):
    """Accepts '2026-11-16 10:00', 'November 16, 10AM', 'Nov 16 10:30am', '11/16 10am', 'Nov 16' (-> 9:00).
    The year is always 2026 (the dataset's month is November 2026)."""
    t = re.sub(r"\s+", " ", text.strip().lower().replace(",", " ").replace(".", ""))
    t = re.sub(r"(\d)\s*(am|pm)\b", r"\1\2", t)
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d", "%B %d %I%p", "%B %d %I:%M%p", "%b %d %I%p", "%b %d %I:%M%p",
                "%B %d %H:%M", "%b %d %H:%M", "%m/%d %I%p", "%m/%d %I:%M%p", "%m/%d %H:%M", "%B %d", "%b %d", "%m/%d"):
        has_year = "%Y" in fmt
        try:  # parse with an explicit year (avoids Python's "no year" ambiguity warning)
            d = datetime.strptime(t if has_year else f"2026 {t}", fmt if has_year else f"%Y {fmt}")
        except ValueError:
            continue
        if "%H" not in fmt and "%I" not in fmt:
            d = d.replace(hour=9)
        return d
    raise ValueError(f"I couldn't read the date {text!r}. Try: \"Nov 16 10am\" or \"2026-11-16 10:00\".")


def stage(name, msg, col=BLUE):
    print(f"  {c(col, name.ljust(12))} {msg}", flush=True)


# ------------------------------------------------------------------ live hooks (printing only)
def install_hooks():
    mp, rf, dc = A.make_plan, A.reflect, A.decide

    def plan(*a):
        r = mp(*a)
        steps = "; ".join(_step(s) for s in r.get("steps", [])) or "(none)"
        stage("① PLAN", f"{len(r.get('steps', []))} steps: {steps}" + (c(RED, "  [risk: sensitive]") if r.get("risk") == "sensitive" else ""))
        return r

    def refl(*a):
        r = rf(*a)
        stage("③ REFLECT", ("more lookups: " + "; ".join(_step(s) for s in r)) if r else "nothing missing")
        return r

    def dec(*a):
        r = dc(*a)
        stage("④ DECIDE", f"compute: {r.get('compute')} · action: {r.get('tool')}")
        return r

    A.make_plan, A.reflect, A.decide = plan, refl, dec

    og, oc = E.Executor.gather, E.Executor.compute

    def gather(self, steps):
        before = set(self.evidence)
        og(self, steps)
        new = [k for k in self.evidence if k not in before]
        if new:
            kinds = {}
            for k in new:
                t = self.evidence[k].split(" ", 1)[0]
                kinds[t] = kinds.get(t, 0) + 1
            stage("② GATHER", f"{len(new)} items: " + ", ".join(f"{v} {k.lower()}" for k, v in kinds.items()), YEL)

    def compute(self, op, request):
        r = oc(self, op, request)
        last = self.notes[-1] if self.notes else ""
        stage("⑥ COMPUTE", last[:150], GRN)
        return r

    E.Executor.gather, E.Executor.compute = gather, compute


def _step(s):
    t = s.get("type")
    if t == "search":
        return f"search '{(s.get('query') or '')[:40]}'"
    if t == "calendar_day":
        return f"calendar {s.get('date')}"
    if t == "read_file":
        return f"read {s.get('path')}"
    if t == "compute":
        return f"compute {s.get('op')}"
    if t == "act":
        return f"act {s.get('tool')}"
    return str(t)


class LiveToolBox(ToolBox):
    """Prints every tool call as it happens (the engine's tools are unchanged)."""
    QUIET = {"sync", "memory.search"}

    def call(self, name, args=None):
        r = super().call(name, args)
        n = name.replace("_", ".", 1) if "." not in name else name
        if n not in self.QUIET and n != "ask.user":
            short = ", ".join(f"{k}={v}" for k, v in (args or {}).items() if k not in ("body",))[:110]
            if isinstance(r, dict) and r.get("error"):
                res = c(RED, r["error"])
            elif isinstance(r, dict) and "events" in r:
                res = f"{len(r['events'])} events"
            elif isinstance(r, dict) and r.get("ok"):
                res = c(GRN, "done")
            else:
                res = "ok"
            print(f"  {c(DIM, '   tool ▸')} {n}({short}) → {res}", flush=True)
        return r


class TerminalUser:
    def reply(self, question):
        print()
        ans = input(f"  {c(CYAN + ';1', 'AI asks ▸')} {question}\n  {c(BOLD, 'You     ▸')} ")
        return ans, approves(ans)


# ------------------------------------------------------------------ demo loop
def header(data, now):
    p = data.profile
    bar = "═" * 74
    print(c(DIM, bar))
    print(f"  {c(BOLD, 'Model A demo')}  |  user: {p['name']} ({p['role']})")
    print(f"  today: {now:%A %b} {now.day}, {now:%Y %H:%M}  |  model: Qwen3.5-9B (local)  |  dataset never modified")
    print(f"  commands: /changes /undo /save NAME /load NAME /reset /today Nov 18 2pm /help /quit")
    print(c(DIM, bar))
    print(c(DIM, "  try: What's on my calendar tomorrow?  ·  How much did I spend on groceries this month?"))
    print(c(DIM, "       Add coffee with a friend on Saturday at 11  ·  remember I don't do meetings before 10"))


def show_changes(s: Session, visible):
    orig = {e["id"]: e for e in visible.events}
    print(c(BOLD, "  session changes (sticky notes on top of the original data):"))
    if not (s.created_events or s.sent_emails or [m for m in s.memories if m["status"] == "active"]
            or any(any(orig.get(e, {}).get(k) != v for k, v in ch.items()) for e, ch in s.updates.items())):
        print("    (none - the calendar and inbox are exactly as in the dataset)")
    for e in s.created_events.values():
        print(f"    + added    {e['title']}  {e['start']} → {e['end'][11:]}")
    for eid, ch in s.updates.items():
        o = orig.get(eid, {})
        if all(o.get(k) == v for k, v in ch.items()):
            continue  # changed and then undone: nothing to show
        print(f"    ~ changed  {o.get('title', eid)}: {o.get('start', '')} → {ch.get('start', '')}")
    for m in s.sent_emails:
        print(f"    > sent     to {', '.join(t['address'] for t in m['to'])}: {m['subject']}")
    for m in s.memories:
        if m["status"] == "active":
            print(f"    ★ memory   {m['fact']}  (from {m['source']['type']}, {m['created_at']})")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", default="user_26")
    ap.add_argument("--today", default="2026-11-17 09:00")
    ap.add_argument("--dataset", default="dataset")
    args = ap.parse_args()

    install_hooks()
    data = load_user(args.dataset, args.user)
    visible = load_user(args.dataset, args.user, with_eval=False)
    try:
        now = parse_today(args.today)
    except ValueError as e:
        print(e)
        return
    session = Session(args.user)
    last_agent, turn, history = None, 0, []
    header(visible, now)

    while True:
        try:
            msg = input(f"\n{c(BOLD, 'You ▸')} ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nbye")
            return
        if not msg:
            continue
        if msg.startswith("/"):
            cmd, _, arg = msg.partition(" ")
            if cmd in ("/quit", "/exit"):
                print("bye")
                return
            if cmd == "/help":
                print(__doc__)
            elif cmd == "/changes":
                show_changes(session, visible)
            elif cmd == "/undo":
                e = session.undo_last()
                print(f"  undone: {e['tool']} {e['args']}" if e else "  nothing to undo")
            elif cmd == "/reset":
                session, last_agent, history = Session(args.user), None, []
                print("  session cleared - back to the original month (conversation forgotten too)")
            elif cmd == "/save" and arg:
                session.save(SESSIONS / arg)
                print(f"  saved → model_a/runs/sessions/{arg}/")
            elif cmd == "/load" and arg:
                session, last_agent = Session.load(SESSIONS / arg), None
                print(f"  loaded model_a/runs/sessions/{arg}/")
            elif cmd == "/today" and arg:
                try:
                    now = parse_today(arg)
                    print(f"  today is now {now:%A %b} {now.day}, {now:%H:%M}")
                except ValueError as e:
                    print(f"  {e}")
            else:
                print("  unknown command - try /help")
            continue

        turn += 1
        session.begin_task(f"demo-{turn}", now)
        tools = LiveToolBox(visible, session, TerminalUser(), data.secrets)
        t0 = time.time()
        agent = None
        seen = len(last_agent.ex.notes) if last_agent else 0
        try:
            if last_agent and A.UNDO.search(msg) and last_agent.ex.last_write:
                session.approved = True  # an explicit instruction from you
                last_agent.ex.tools = tools
                answer = last_agent.followup(msg)
                agent = last_agent
            else:
                seen = 0
                agent = A.ModelA()
                stage("SNAPSHOT", "syncing visible data and building the search index…", YEL)
                answer = agent.start(msg, tools, {**context_for(visible, now), "history": history})
            for n in agent.ex.notes[seen:]:  # only this turn's actions
                if n.startswith(("ACTION", "UNDO", "BLOCKED")):
                    stage("⑦ ACT" if not n.startswith("UNDO") else "UNDO", n, GRN if "DONE" in n else RED)
            last_agent = agent
        except Exception as e:  # keep the demo alive on any error
            answer = c(RED, f"(error: {type(e).__name__}: {e})")
        history.append((msg, re.sub(r"\x1b\[[0-9;]*m", "", answer)))
        answer = re.sub(r"\*\*(.+?)\*\*", lambda m: c(BOLD, m.group(1)), answer)  # Markdown bold -> real bold
        answer = re.sub(r"(?m)^\s*\*\s+", "  - ", answer)                              # "* item" -> "  - item"
        print(f"\n{c(BLUE + ';1', 'AI  ▸')} {answer}")
        calls = agent.usage.get("llm_calls", 0) if agent else 0
        print(c(DIM, f"      ({time.time() - t0:.0f}s, {calls} model calls)"))


if __name__ == "__main__":
    main()
