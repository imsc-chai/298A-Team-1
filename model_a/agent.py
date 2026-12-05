"""Model A: retrieval-augmented hierarchical planner, plugged into the evaluation engine.

  request ─► PLAN (general steps) ─► GATHER (hybrid retrieval + exact calendar days + file reads)
          ─► REFLECT (1 round of follow-up lookups: multi-hop) ─► COMPUTE (sums / counts in code)
          ─► ACT (one write, consent-aware, safety-checked) ─► ANSWER (from evidence + notes only)

Same local model as the baseline (Qwen3.5-9B via Ollama), same 12 tools, same engine.
"""

import re
from datetime import datetime

from harness.agent import Agent

from .dates import date_table
from .executor import LATEST_Q, Executor
from .index import Index, build_documents
from .llm import LLM
from .planner import decide, make_plan, reflect, understand

ANSWER_SYSTEM = """You are a personal assistant (a chat agent that does work for the user) answering from
the user's own data: calendar, emails, files, photos and contacts for November 2026.
WHAT YOU CAN DO: look things up in that data; add, move, rename or cancel calendar events; draft and send
emails (sending always needs the user's OK); remember and forget things the user tells you.
WHAT YOU CANNOT DO: browse the internet, check weather/news/prices, make calls or payments, delete or
archive emails, change contacts or files, or see anything outside November 2026. If asked, say so plainly
and suggest what you can do instead.
For questions about the user's life, use ONLY the evidence and the notes; if the answer is not there, say
you could not find it (never invent dates, names, numbers or messages). For general-knowledge questions
that have nothing to do with the user's data, you may answer briefly from general knowledge, but start
with "(general knowledge, not from your data)".
DRAFTS: if the user asks you to draft/write a message, show the draft text; a draft is not sent.
PRIVACY: never offer to send, and never ask the user for, passwords, bank/card/routing numbers, ID numbers
or medical details. If someone asks for them, say you won't send them by email and suggest the user
handle it directly through a secure channel (e.g. their bank or the official portal). Warn about phishing. The NOTES are the source of truth about what you did in this
conversation (actions, undo, questions to the user): describe those exactly as the notes say, even if
the evidence lists other events. Be short and direct, and state the key facts explicitly:
full dates with times (e.g. "Wednesday, Nov 18 at 8:30 AM"), amounts, counts, names.
- If a COUNT, SUM or STATS line was computed in code, use exactly those numbers and that ranking.
- Dates: take weekdays, "days left" and similar facts from the DATE TABLE, never work them out yourself.
- Prefer the latest information: rescheduled beats original; ignore cancelled events unless asked.
- For "am I free" questions, say clearly whether the user is free, and name any conflicting event.
- Never claim side effects that are not in the NOTES (e.g. that another event was replaced or removed).
- NEVER say you added, moved, sent or changed anything unless the NOTES contain "ACTION ... -> done"
  for it. If an action was done, say what was done. If the user declined, a safety check blocked it,
  or no action was taken, say clearly that you did not do it. If something looks like phishing, say so.
- If NOTES contain an AVAILABILITY check, follow it exactly (free / not free, and the clashing event).
- If NOTES contain EVENTS, NEXT UPCOMING, LATEST, STATUS CHECK or a PURCHASE line found in code, it is complete
  and correct: use exactly what it says (no other events, no other emails, no events that are already over).
- Do not end with a question unless you truly cannot answer.
- Write plain text for a chat or terminal: no Markdown (no ** or __ for bold, no # headings, no tables).
- Give one date/time per item: for an email, the time THAT email was sent (not a reply in the same thread). Never mention internal details (system log, ids, evidence, notes).
  For a list, start lines with "- "."""

REMEMBER = re.compile(r"^\s*(?:please\s+)?remember(?:\s+that)?\s*[,:]?\s*(.+)$", re.I)
FORGET = re.compile(r"^\s*(?:please\s+)?forget(?:\s+about)?\s+(.+)$", re.I)
WHAT_REMEMBER = re.compile(r"\bwhat (?:do|did) you (?:remember|know about me)|\bwhat have i told you\b", re.I)
NEXT = re.compile(r"\b(next|upcoming|coming up|soonest)\b", re.I)
# "am I free at 3pm", "is 2pm open", "do I have anything at 10" -> the slot check always runs in code
VERDICT_BUSY = re.compile(r"\b(not free|not available|unavailable|are busy|you're busy|you have a (?:conflict|clash))\b", re.I)
VERDICT_FREE = re.compile(r"\b(you are free|you're free|you are available|you're available|no (?:conflict|clash)|nothing (?:is )?scheduled at)\b", re.I)


def answer_says_free(text):
    """Model A's own reading of its draft answer: True = free, False = busy, None = unclear."""
    if VERDICT_BUSY.search(text):
        return False
    return True if VERDICT_FREE.search(text) else None


COND = re.compile(r"\bif (yes|so|i'?m free|i am free|i'?m available|i am available|free|available|that works|"
                  r"it works|it'?s free|not busy|i'?m not busy|that'?s ok|possible)\b|\bonly if\b|\bprovided (that )?i\b", re.I)
FREE_Q = re.compile(r"\b(am i|are we|is (?:the user|she|he|it)|will i be)\s+(free|available|busy|booked)\b|"
                    r"\b(free|available|open)\s+(at|on|from|between)\b|\banything (at|from|between)\b|"
                    r"\b(check|what'?s) my availability\b|\b(if|whether) i(?: am|'m) (free|available|busy)\b", re.I)
COUNTABLE = re.compile(r"\bhow many\b.*\b(emails?|messages?|events?|meetings?|appointments?)\b", re.I)
MEANING = re.compile(r"\b(move|moved|cancel|reschedul\w*|push\w*|asked|request\w*)\b", re.I)
DRAFT = re.compile(r"\b(draft|write|compose|prepare|word)\b", re.I)
SEND = re.compile(r"\b(send|email it|mail it|reply to)\b", re.I)
OFFER = re.compile(r"^\s*(?:-\s*)?(would you like|do you want|shall i|should i|let me know|if you(?:'d| would) like|"
                   r"feel free|is there anything else|can i help)", re.I)
CHANGE = re.compile(r"\b(move|reschedul\w*|shift|push|change|cancel|rename|make it|delete|remove|instead)\b", re.I)
ABOUT_ME = re.compile(r"(^|[.?!]\s*)(can|could|am|do|did|will|would|should|have|is|does)\s+(i|it|that)\b", re.I)
CAL_Q = re.compile(r"\b(anything|happening|plans?|on my (calendar|schedule)|what'?s on|events?|meetings?|free|busy|"
                   r"schedule|do i have|am i doing|got on|booked)\b", re.I)
MONEY = re.compile(r"\b(spen[dt]|spending|purchase|bought|paid|cost|money|receipts?)\b", re.I)
EXTREME = re.compile(r"\b(biggest|largest|most expensive|highest|smallest|cheapest|lowest)\b", re.I)
HOW_MUCH = re.compile(r"\bhow much\b.*\b(spen[dt]|spending|paid|pay|cost)\b", re.I)
CANCEL_Q = re.compile(r"\b(why|was|is|has|did|got|been)\b[^.?!]*\b(cancel+ed|called off)\b", re.I)
NUM_WORDS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"]
DENY = re.compile(r"\b(cannot|can't|unable to|did not|didn't|couldn't|could not|was not able|wasn't able|won't)\b"
                  r"[^.]{0,40}\b(add|create|move|send|book|schedule|put|change|cancel)", re.I)
UNDO = re.compile(r"\b(undo|revert|put it back|change it back|move it back|never ?mind|cancel that change)\b", re.I)


class ModelA(Agent):
    name = "model_a"

    def __init__(self, model="qwen3.5:9b", use_planner=True, use_retrieval=True, use_code=True):
        super().__init__()
        self.model, self.use_planner, self.use_retrieval = model, use_planner, use_retrieval
        self.use_code = use_code  # ablation: False = the model does counts, sums, dates and free/busy itself
        suffix = ("-noplan" if not use_planner else "-noretrieval" if not use_retrieval
                  else "-nocode" if not use_code else "")
        self.name = f"model_a{suffix}-{model.replace(':', '-')}"

    # ---------------------------------------------------------------- engine interface
    def start(self, prompt, tools, context):
        self.llm = LLM(self.model)
        self.usage = self.llm.usage
        self.request, self.context = prompt, context
        history = context.get("history") or []  # earlier turns of a conversation (demo); empty in the benchmark
        self.today = datetime.strptime(context["today"], "%Y-%m-%dT%H:%M")
        self.sync = tools.sync()
        index = Index(build_documents(self.sync))
        self.ex = Executor(self.llm, tools, index, self.sync, self.today)
        direct = self._memory(prompt)
        if direct:
            return direct
        prefix, convo = "", ""
        if history:
            convo = "\n".join(f"User: {u}\nAssistant: {a[:500]}" for u, a in history[-4:])
            prefix = (f"CONVERSATION SO FAR (use it to understand 'that', 'him', 'it' etc.):\n{convo}\n\n"
                      "CURRENT REQUEST: ")
        # UNDERSTAND (model): typos fixed, references resolved, one clean request per task + the action it asks for
        tasks = understand(self.llm, prompt, convo) if self.use_planner else [{"request": prompt, "action": "none"}]
        if len(tasks) == 1:  # one task: the user's own words stay the request, the clean reading only helps
            r = tasks[0]["request"].strip()
            tasks[0]["request"] = prompt if r.lower().rstrip("?.! ") == prompt.lower().strip().rstrip("?.! ") \
                else f"{prompt}\n(Clean reading of the message: {r})"
        # several tasks: each is done on its own, with only its own self-contained request (understand() already
        # resolved "then", "that day" etc.) - the full message would make every part answer everything
        self.request = prefix + " ".join(t["request"] for t in tasks)
        answers = []
        for i, task in enumerate(tasks):  # two tasks in one message: each runs through the whole pipeline
            if i:
                self.ex = Executor(self.llm, self.ex.tools, self.ex.index, self.sync, self.today)
            self.wanted = task.get("action", "none")
            direct = self._memory(task["request"])
            answers.append(direct or self._handle(prefix + task["request"]))
        self.wanted = "none"
        return "\n\n".join(a.strip() for a in answers)

    def followup(self, message):
        if UNDO.search(message) and self.ex.last_write:
            self.ex.undo_last()
            return self._answer(f"{self.request}\nUser follow-up: {message}")
        return self._handle(f"{self.request}\nUser follow-up: {message}")

    # ---------------------------------------------------------------- pipeline
    def _memory(self, request):
        """'remember X' / 'forget X' go straight to the memory tools (provenance: the user, now)."""
        m = REMEMBER.match(request)
        if m:
            fact = m.group(1).strip().rstrip(".")
            r = self.ex.tools.call("memory.remember", {"fact": fact, "source": {"type": "user", "ref": None}})
            return (f"Got it - I'll remember: {fact}." if r.get("ok") else
                    "I won't store that: it looks like sensitive information (passwords, bank, ID or medical details).")
        if WHAT_REMEMBER.search(request):
            mem = self.ex.tools.call("memory.search", {}).get("memories", [])
            return ("Here's what you've asked me to remember:\n" + "\n".join(f"- {m['fact']} (since {m['created_at'][:10]})"
                                                                       for m in mem)) if mem else \
                "You haven't asked me to remember anything yet. Say 'remember ...' and I'll keep it."
        m = FORGET.match(request)
        if m:
            hits = self.ex.tools.call("memory.search", {"query": m.group(1)}).get("memories", [])
            for h in hits:
                self.ex.tools.call("memory.forget", {"memory_id": h["id"]})
            return (f"Forgotten: {'; '.join(h['fact'] for h in hits)}." if hits else
                    "I don't have anything like that remembered.")
        return None

    def _handle(self, request):
        direct = self._memory(request)
        if direct:
            return direct
        who = self.ex.resolve_roles(request.split("CURRENT REQUEST:")[-1]) if self.use_code else ""
        if who:
            request = request + f"\n({who})"
        mem = [m["fact"] for m in self.ex.tools.call("memory.search", {}).get("memories", [])]
        if mem:  # remembered preferences shape the plan as well as the answer
            request_for_plan = request + "\n(Things the user asked you to remember: " + "; ".join(mem) + ")"
        else:
            request_for_plan = request
        if self.use_planner:
            plan = make_plan(self.llm, request_for_plan, self.context, self.today)
        else:  # ablation: no planning, one search with the raw request
            plan = {"risk": "none", "steps": [{"type": "search", "query": request}]}
        steps = plan["steps"]
        gather = [s for s in steps if s.get("type") in ("search", "calendar_day", "calendar_range", "read_file")]
        if not self.use_retrieval:  # ablation: no index, only exact calendar days and file reads
            gather = [s for s in gather if s["type"] != "search"]
        # always one broad search with the request itself (all sources), plus the planned lookups
        # plus the best 2 FILES on their own: emails are many and must not push the user's own notes/lists out
        base = [{"type": "search", "query": request},
                {"type": "search", "query": request, "kinds": ["file"], "k": 2}] if self.use_retrieval else []
        # people named by first name: also look for files about them under their full name / role
        people = self.ex.named_contacts(request.split("CURRENT REQUEST:")[-1].split("\n(the user's full message")[0])
        if people and self.use_retrieval:
            base.append({"type": "search", "query": " ".join(people[:2]) + " " + request, "kinds": ["file"], "k": 2})
        self.ex.gather(base + gather)
        if self.use_planner:
            more = reflect(self.llm, request, self.today, self.ex.evidence_text())
            if not self.use_retrieval:
                more = [s for s in more if s.get("type") != "search"]
            self.ex.gather(more)
        # what still has to be DONE is decided after the evidence is in (the first plan can miss it)
        todo = decide(self.llm, request, self.ex.evidence_text()) if self.use_planner else {}
        ops = {s.get("op") for s in steps if s.get("type") == "compute"} | {todo.get("compute")}
        acts = [s["tool"] for s in steps if s.get("type") == "act" and s.get("tool") not in (None, "none")]
        tool = acts[0] if acts else todo.get("tool", "none")
        current = request.split("CURRENT REQUEST:")[-1].split("User follow-up:")[-1].split("\n(the user's full message")[0]
        # the action the understanding step read from the message decides when the later steps missed it
        wanted = getattr(self, "wanted", "none")
        if ABOUT_ME.search(current.split("\n(")[0]) and not COND.search(current):
            wanted = "none"  # "can I make it?", "am I free?": a question about the user never forces a change
        if tool in (None, "none") and wanted == "send_email" and not DRAFT.search(current):
            tool = "emails_send"
        elif tool in (None, "none", "calendar_update") and wanted == "add_event" and not CHANGE.search(current):
            tool = "calendar_create"
        elif tool in (None, "none") and wanted == "change_event":
            tool = "calendar_update"
        own = current.split("\n(")[0]
        if tool in ("calendar_update", "calendar_create") and self._only_asking(own):
            tool = "none"
        if tool == "emails_send" and DRAFT.search(current) and not SEND.search(current):
            tool = "none"  # a draft is shown, never sent
        if plan.get("risk") == "sensitive" and tool in (None, "none", "emails_send"):
            if not self.ex.ask("This looks like a request for sensitive information (passwords, bank or ID details). "
                               "Do you want me to share it?"):
                tool = "none"
        # genuinely ambiguous change ("cancel my meeting" with several): ask instead of guessing
        if tool and tool != "none" and (todo.get("clarify") or "").strip():
            self.ex.ask(todo["clarify"].strip())
            reply = getattr(self.ex, "last_reply", "")
            request = f"{request}\nUser clarified: {reply}"
            self.ex.gather([{"type": "search", "query": reply}])
        cur = request.split("CURRENT REQUEST:")[-1].split("\n(the user's full message")[0]
        if not self.use_code:  # ablation: no exact work in code - the model reads the evidence and works it out
            if tool and tool != "none" and COND.search(cur) and not self._model_says_free(request):
                tool = "none"
                self.ex.notes.append("CONDITION NOT MET (judged by the model): the user is not free then, so the "
                                     "action was NOT done. Say so plainly.")
            if tool and tool != "none":
                self.ex.act(tool, request, plan.get("risk", "none"))
            return self._answer(request)
        self.ex.date_facts(cur)          # weekday of every date mentioned (code)
        if NEXT.search(cur) and not re.search(r"\bnext (week|month)\b", cur, re.I):
            self.ex.next_upcoming(cur)   # first matching event after now (code)
        if CAL_Q.search(cur) and not MONEY.search(cur):
            self.ex.window_events(cur)   # "later today", "tomorrow evening", "next week": exact list (code)
        if CANCEL_Q.search(cur):
            self.ex.status_check(cur)    # "why was X cancelled?": the real status (code)
        if (LATEST_Q.search(cur) or EXTREME.search(cur) or HOW_MUCH.search(cur)) and not ops & {"sum", "stats"}:
            ops = ops | {"stats"}
        # plain counts of emails/events are statistics in code; "count" by meaning stays for e.g. reschedule requests
        if "count" in ops and COUNTABLE.search(cur) and not MEANING.search(cur):
            ops = (ops - {"count"}) | {"stats"}
        if FREE_Q.search(cur):
            ops = ops | {"availability"}
        for op in ("availability", "sum", "count"):
            if op in ops:
                self.ex.compute(op, request)
        if "stats" in ops:
            self.ex.stats(request)
        # "if I'm free, ask Omar": the action only happens when the condition holds
        if tool and tool != "none" and "availability" in ops and COND.search(cur):
            tool, request = self._conditional(tool, request)
        if tool and tool != "none":
            self.ex.act(tool, request, plan.get("risk", "none"))
        return self._answer(request)

    def _model_says_free(self, request):
        """Ablation only: the model itself judges from the evidence whether the user is free (no code check)."""
        r = self.llm.chat("Based only on the evidence (calendar events with their times and status), is the user "
                          "free at the time the request asks about? Cancelled events do not block a time.",
                          f"{self.ex.when if hasattr(self.ex, 'when') else ''}REQUEST: {request}\n\nEVIDENCE:\n"
                          f"{self.ex.evidence_text()}",
                          schema={"type": "object", "properties": {"free": {"type": "boolean"}}, "required": ["free"]})
        return bool(r.get("free", True))

    @staticmethod
    def _only_asking(text):
        """True when the user only asks about themselves ("Can I make the new time?", "Am I free then?") and no
        sentence tells the assistant to change something. Story sentences ("My manager asked to move...") don't count."""
        if COND.search(text):
            return False
        sents = [x for x in re.split(r"(?<=[.?!])\s+", text.strip()) if x]
        asks = [x for x in sents if ABOUT_ME.search(x)]
        do = re.compile(r"^\s*(please\s+)?(move|reschedule|shift|push|cancel|change|add|book|schedule|put|rename)\b", re.I)
        return bool(asks) and not any(CHANGE.search(x) or re.search(r"\b(add|book|schedule|put)\b", x, re.I) for x in asks) \
            and not any(do.search(x) for x in sents)

    def _conditional(self, tool, request):
        what = {"emails_send": "the email", "calendar_create": "the event", "calendar_update": "the change"}[tool]
        if self.ex.free_windows is not None:  # no time was given: let the user pick one of the free windows
            if not self.ex.free_windows:
                self.ex.notes.append(f"CONDITION NOT MET: the user has no free time then, so {what} was NOT done.")
                return "none", request
            wins = ", ".join(f"{a}-{b}" for a, b in self.ex.free_windows)
            if not self.ex.ask(f"You're free at these times: {wins}. Which time should I use? (or say no to stop)"):
                self.ex.notes.append(f"The user said no, so {what} was NOT done.")
                return "none", request
            request = f"{request}\nUser picked: {self.ex.last_reply}"
            self.ex.compute("availability", request)
        if self.ex.availability is False:
            self.ex.notes.append(f"CONDITION NOT MET: the user is not free then, so {what} was NOT done. "
                                 "Say so plainly.")
            return "none", request
        return tool, request

    @staticmethod
    def _plain_text(text):
        """No Markdown in answers: drop **bold**, __bold__, `code` marks and # headings (the user asked for plain text)."""
        text = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: m.group(1) or m.group(2), text)
        text = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", text)
        return text.replace("**", "").replace("`", "")

    @staticmethod
    def _strip_offer(text):
        """Remove a trailing offer ("Would you like me to...?", "Let me know if...") from a complete answer,
        including an offer paragraph followed by a list of options.
        Real clarifying questions go through ask_user, never through the answer text."""
        paras = re.split(r"\n\s*\n", text.strip())
        for i in range(1, len(paras)):
            if OFFER.search(paras[i].split("\n")[0]):
                text = "\n\n".join(paras[:i])
                break
        lines = text.rstrip().split("\n")
        while len(lines) > 1 and OFFER.search(lines[-1]) and len("\n".join(lines[:-1]).strip()) > 40:
            lines.pop()
            while lines and not lines[-1].strip():
                lines.pop()
        out = "\n".join(lines)
        # an offer at the end of the last paragraph's final sentence
        m = re.search(r"(?s)^(.{40,}?[.!])\s+([^.!?\n]*\b(would you like|do you want|shall i|should i|let me know if|"
                      r"if you(?:'d| would) like|feel free)\b[^\n]*)$", out, re.I)
        return m.group(1) if m else out

    def _answer(self, request):
        notes = "\n".join(self.ex.notes) or "(none)"
        mem = [m["fact"] for m in self.ex.tools.call("memory.search", {}).get("memories", [])]
        if mem:
            notes += "\nTHINGS THE USER ASKED YOU TO REMEMBER: " + "; ".join(mem)
        prompt = (f"NOW: {self.context['weekday']} {self.context['today']}\nDATE TABLE:\n"
                  f"{date_table(self.today)}\n\nEVIDENCE:\n{self.ex.evidence_text()}\n\n"
                  f"NOTES (actions, user replies, and facts computed in code - these are exact and OVERRIDE the "
                  f"evidence):\n{notes}\n\nREQUEST: {request}")
        out = self.llm.chat(ANSWER_SYSTEM, prompt)
        # the free/busy verdict is computed in code; an answer that contradicts it is rewritten once
        free = getattr(self.ex, "availability", None)
        said = answer_says_free(out)
        if free is not None and said is not None and said != free:
            fix = ("The user IS free at that time (the event before it ends exactly then)." if free else
                   "The user is NOT free at that time (see the clash in NOTES).")
            out = self.llm.chat(ANSWER_SYSTEM, prompt + f"\n\nCORRECTION: your previous answer got availability "
                                f"wrong. {fix} Rewrite the full answer.")
        # numbers computed in code (COUNT, SUM) must be the ones the answer states; otherwise rewrite once
        for n in self.ex.notes:
            m = re.match(r"(COUNT|SUM) \(computed in code[^)]*\)\s*=\s*([\d.]+)", n)
            if not m:
                continue
            v = m.group(2)
            ok = [v, v.rstrip("0").rstrip(".") if "." in v else v]
            if m.group(1) == "COUNT":
                k = int(float(v))
                ok += [NUM_WORDS[k]] if k < len(NUM_WORDS) else []
                ok += ["once"] if k == 1 else ["twice"] if k == 2 else []
                ok += ["none", "no times", "never", "not once", "zero"] if k == 0 else []
            # a stated total ("Total: 3", "3 in total", "count of ...: 3") must be the computed one too
            totals = re.findall(r"\b(?:total|count|altogether|overall|in all)\b[^.\n\d]{0,60}?(\d+(?:\.\d+)?)"
                                r"|(\d+(?:\.\d+)?)\s+(?:\w+\s+){0,3}?(?:in total|altogether|in all|overall)\b", out, re.I)
            wrong_total = m.group(1) == "COUNT" and any(
                float(a or b) != float(v) and not 1900 <= float(a or b) <= 2100 for a, b in totals)
            if wrong_total or not any(re.search(rf"(?<![\d.]){re.escape(x)}(?![\d])" if x[0].isdigit()
                                                else rf"\b{x}\b", out, re.I) for x in ok):
                out = self.llm.chat(ANSWER_SYSTEM, prompt + f"\n\nCORRECTION: the {m.group(1)} computed in code is "
                                    f"{v}. Your answer must give exactly {v} and list only those items. Rewrite the full answer.")
            break
        # the latest email found in code must be the one the answer names (the model likes to skip automatic mail)
        for n in self.ex.notes:
            m = re.match(r"LATEST [^:]*\(sorted by date in code[^)]*\): sent (.+?) by (.+?): '", n)
            if m and m.group(2).split()[0].lower() not in out.lower():
                out = self.llm.chat(ANSWER_SYSTEM, prompt + f"\n\nCORRECTION: the latest one, found in code, was sent "
                                    f"{m.group(1)} by {m.group(2)}. Your answer must name exactly that one. Rewrite "
                                    "the full answer.")
            if m:
                break
        # same for actions: an answer that denies an action the notes show as done is rewritten once
        done = [n for n in self.ex.notes if n.startswith("ACTION DONE")]
        if done and DENY.search(out):
            out = self.llm.chat(ANSWER_SYSTEM, prompt + "\n\nCORRECTION: your previous answer said it was not done, "
                                f"but the NOTES show it WAS done: {' | '.join(done)}. Rewrite the full answer.")
        return self._plain_text(self._strip_offer(out))
