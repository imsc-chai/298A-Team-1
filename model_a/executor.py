"""Model A, part 3: the executor. Runs the plan's steps with the retriever and the engine's tools.

  gather   search / calendar_day / read_file  -> an evidence set (deduplicated, kept small)
  compute  sum or count, done IN CODE from what the model extracts (no arithmetic by the model)
  act      one write; asks the user when the tool requires confirmation
  safety   code check before anything leaves: nothing that looks like a password, card, account or
           ID number is ever sent; sensitive requests are confirmed with the user first
"""

import csv
import io
import re
from datetime import datetime, timedelta

from .dates import date_table, mentioned_dates, period

from .index import _when

EVIDENCE_CHARS = 700
SENSITIVE = re.compile(r"(password|passcode|\bpin\b|ssn|social security|routing|account number|card number|"
                       r"\b\d[\d -]{7,}\d\b)", re.I)

COUNT_SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": {
    "type": "object", "properties": {"source": {"type": "string"}, "what": {"type": "string"},
                                     "original_date": {"type": "string"},
                                     "done_by_named_person": {"type": "boolean"}},
    "required": ["source", "what", "original_date", "done_by_named_person"]}}}, "required": ["items"]}
SUM_SCHEMA = {"type": "object", "properties": {
    "csv_filters": {"type": "array", "items": {"type": "object", "properties": {
        "path": {"type": "string"}, "column": {"type": "string"}, "equals": {"type": "string"}},
        "required": ["path", "column", "equals"]}},
    "extra": {"type": "array", "items": {"type": "object", "properties": {
        "source": {"type": "string"}, "amount": {"type": "number"}}, "required": ["source", "amount"]}}},
    "required": ["csv_filters", "extra"]}
SLOT_SCHEMA = {"type": "object", "properties": {"start": {"type": "string"}, "end": {"type": "string"},
                                                "moving_event_id": {"type": "string"}}, "required": ["start", "end"]}
GENERIC = {"purchase", "purchases", "spending", "spend", "spent", "money", "email", "emails", "message", "messages",
           "event", "events", "meeting", "meetings", "item", "items", "transaction", "transactions", "thing", "things",
           "expense", "expenses", "bought", "buy"}
STATS_SCHEMA = {"type": "object", "properties": {
    "source": {"type": "string", "enum": ["emails", "events", "spending"]},
    "group_by": {"type": "string", "enum": ["sender", "recipient", "day", "weekday", "category", "merchant", "title", "none"]},
    "metric": {"type": "string", "enum": ["count", "sum", "latest"]},
    "filter_text": {"type": "string"}, "from": {"type": "string"}, "to": {"type": "string"},
    "folder": {"type": "string", "enum": ["inbox", "sent", "any"]}, "only_with_people": {"type": "boolean"}},
    "required": ["source", "group_by", "metric"]}
ACT_SCHEMA = {"type": "object", "properties": {
    "event_id": {"type": "string"}, "title": {"type": "string"}, "start": {"type": "string"},
    "end": {"type": "string"}, "location": {"type": "string"}, "status": {"type": "string"},
    "to": {"type": "array", "items": {"type": "string"}}, "subject": {"type": "string"},
    "body": {"type": "string"}, "in_reply_to": {"type": "string"}}}


CLOCK = re.compile(r"\b\d{1,2}(:\d{2})?\s*(am|pm|a\.m\.|p\.m\.)|\b\d{1,2}:\d{2}\b|\b(noon|midnight)\b|"
                   r"\bat \d{1,2}\b|\b\d{1,2}\s*o'?clock\b", re.I)
DURATION = re.compile(r"\bfor (?:an? |half an? |\d+ |one |two |three )?(?:hours?|hrs?|minutes?|mins?)\b|\b(?:until|till|"
                      r"through)\b|\b(?:from|between) .{0,20}\b(?:to|and|-)\b|\d\s*(?:-|–|to)\s*\d|\ball (?:day|morning|"
                      r"afternoon|evening)\b|\b\d+\s*(?:hours?|hrs?|minutes?|mins?)\b", re.I)
REFTIME = re.compile(r"\b(propos\w*|suggest\w*|that time|the time|requested|same time|new time|that slot)\b", re.I)
TIME_WORDS = {"today", "tomorrow", "tonight", "morning", "afternoon", "evening", "night", "week", "next", "this", "later",
              "rest", "day", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "weekend",
              "anything", "happening", "have", "with", "what", "whats", "what's", "free", "busy", "plans", "plan",
              "sometime", "the", "my", "any", "are", "there", "going", "calendar", "schedule", "events", "event",
              "meetings", "meeting", "something", "and", "for", "on", "in", "at", "do", "am", "is", "i'm",
              "still", "left", "coming", "up", "booked", "time", "cancelled", "canceled", "why", "was", "were",
              "got", "been", "has", "did", "who", "when", "where", "how", "which", "about", "that", "upcoming"}
PARTS = {r"\bmorning\b": ("07:00", "12:00"), r"\bafternoon\b": ("12:00", "17:00"),
         r"\b(evening|tonight|night)\b": ("17:00", "22:00")}


LATEST_Q = re.compile(r"\b(last|latest|most recent|newest|recent)\b[^.?!]*\b(e-?mails?|messages?|mail|wrote|emailed|"
                      r"messaged|sent|purchase|bought|paid)\b|\bwho (last )?(e-?mailed|messaged|wrote)\b[^.?!]*\blast\b", re.I)


def _cur(request):
    """The current task's own text (not earlier conversation, not the rest of a multi-task message)."""
    return request.split("CURRENT REQUEST:")[-1].split("\n(the user's full message")[0]


def _mins(a, b):
    f = "%Y-%m-%dT%H:%M"
    return (datetime.strptime(b, f) - datetime.strptime(a, f)).total_seconds() / 60


def event_text(e):
    who = ", ".join(e.get("attendees") or [])
    return (f"CALENDAR EVENT {e['id']}: {e['title']} | {_when(e['start'])} to {e['end'][11:]} | "
            f"location: {e.get('location') or '-'} | with: {who or '-'} | status: {e.get('status')}"
            + (" | ADDED BY THE ASSISTANT in this chat" if e.get("created_by_agent") else ""))


class Executor:
    def __init__(self, llm, tools, index, sync, today=None):
        self.llm, self.tools, self.index, self.sync = llm, tools, index, sync
        self.today = today or datetime.strptime(sync["today"], "%Y-%m-%dT%H:%M")
        self.when = f"NOW: {self.today:%A %Y-%m-%d %H:%M}\nDATE TABLE:\n{date_table(self.today)}\n\n"
        self.evidence = {}          # ref -> text (insertion ordered)
        self.notes = []             # what happened (for the final answer)
        self.availability = self.free_windows = None
        self.last_write = None      # for undo: {"event_id", "previous": {...}}

    # ---------------------------------------------------------------- gather
    def gather(self, steps):
        for st in steps:
            kind = st.get("type")
            if kind == "search" and st.get("query"):
                k = st.get("k") or (12 if any(s.get("op") == "count" for s in steps) else 8)
                for h in self.index.search(st["query"], k=k, kinds=set(st.get("kinds") or []) or None):
                    self._add(h["ref"] + ("" if h["kind"] != "file" else f"#{h['text'][:40]}"), h["text"])
            elif kind == "calendar_day" and re.match(r"\d{4}-\d{2}-\d{2}$", st.get("date", "")):
                r = self.tools.call("calendar.search", {"from": st["date"], "to": st["date"]})
                evs = r.get("events", [])
                self._add(f"day:{st['date']}", f"CALENDAR FOR {st['date']}: "
                          + ("; ".join(event_text(e) for e in evs) if evs else "nothing scheduled"))
                for e in evs:
                    self._add(e["id"], event_text(e))
            elif kind == "calendar_range" and re.match(r"\d{4}-\d{2}-\d{2}", st.get("from", "") or ""):
                to = st.get("to") if re.match(r"\d{4}-\d{2}-\d{2}", st.get("to", "") or "") else st["from"]
                r = self.tools.call("calendar.search", {"from": st["from"][:10], "to": to[:10]})
                evs = [e for e in r.get("events", []) if e.get("status") == "confirmed"]
                upcoming = [e for e in evs if e["start"] >= self.today.strftime("%Y-%m-%dT%H:%M")]
                self._add(f"range:{st['from']}:{to}", f"CALENDAR {st['from'][:10]} to {to[:10]} ({len(evs)} confirmed "
                          f"events; next upcoming: " + (event_text(upcoming[0]) if upcoming else "none") + "):\n"
                          + "\n".join(event_text(e) for e in evs), limit=3500)
            elif kind == "read_file" and st.get("path"):
                r = self.tools.call("files.read", {"path": st["path"]})
                if r.get("type") == "text":
                    self._add(r["path"], f"FILE {r['path']}:\n{r['content']}", limit=4000)
                elif r.get("type") == "image":
                    hit = next((d for d in self.index.docs if d["ref"] == r["path"]), None)
                    if hit:
                        self._add(r["path"], hit["text"], limit=2000)

    def _add(self, ref, text, limit=EVIDENCE_CHARS):
        if ref not in self.evidence:
            self.evidence[ref] = text[:limit]

    def evidence_text(self, max_chars=14000):
        out, n = [], 0
        for txt in self.evidence.values():
            if n + len(txt) > max_chars:
                break
            out.append(txt)
            n += len(txt)
        return "\n---\n".join(out)

    def files_in_evidence(self):
        return sorted({ref.split("#")[0] for ref in self.evidence if "/" in ref.split("#")[0]})

    # ---------------------------------------------------------------- compute (in code)
    def compute(self, op, request):
        if op == "count":
            for h in self.index.search(request, k=20, kinds={"email"}):  # counting needs wide recall
                self._add(h["ref"], h["text"])
            r = self.llm.chat(
                "List every item in the evidence that matches what the user wants counted. One entry per distinct "
                "event (an original request, not replies or quoted copies). Exclude look-alikes: other people with a "
                "similar name, unrelated meetings, messages that confirm or keep a plan. Use the email/event ids as source. "
                "original_date = the date (YYYY-MM-DD) of the meeting/thing that was affected (for a move: its ORIGINAL "
                "date). done_by_named_person = true only if a message from that person shows THEY asked for it; a "
                "cancelled or moved calendar entry on its own does not show who did it (false). When an email and a calendar "
                "entry are about the same change, give ONE entry with the EMAIL as source (it shows who asked).",
                f"REQUEST: {request}\n\n{self._person_mail(request)}EVIDENCE:\n{self.evidence_text()}", schema=COUNT_SCHEMA)
            named = bool(getattr(self, "role_names", None)) or bool(re.search(
                r"\b(did|has|have|had)\s+[A-Z][a-z]+|\b[A-Z][a-z]+\s+(rescheduled|cancel+ed|moved|asked)\b",
                _cur(request)))
            raw = [i for i in r.get("items", []) if not named or i.get("done_by_named_person", True)]
            items = {}  # one per affected thing: the email asking and the calendar change are the same event
            for i in raw:
                key = (i.get("original_date") or "")[:10] if re.match(r"\d{4}-\d{2}-\d{2}", i.get("original_date") or "") \
                    else i["source"]
                items.setdefault(key, f"{i['source']}: {i['what']}")
            dropped = len(r.get("items", [])) - len(raw)
            self.notes.append(f"COUNT (computed in code: one per affected date"
                              + (f", only ones the named person asked for; {dropped} not by them left out" if named else "")
                              + f") = {len(items)}: " + "; ".join(f"{k}: {v}" for k, v in items.items()))
            return len(items)
        if op == "sum":
            # totals often combine a spreadsheet with receipts kept elsewhere: people photograph receipts,
            # so photos get their own search (spreadsheet chunks must not crowd them out)
            for h in self.index.search(request + " receipt total", k=3, kinds={"photo"}):
                self._add(h["ref"], h["text"], limit=2000)
            for h in self.index.search(request + " receipt total", k=6, kinds={"file"}):
                self._add(h["ref"] + f"#{h['text'][:40]}", h["text"], limit=2000)
            # make sure every spreadsheet found is fully available, not just the retrieved chunk
            for path in self.files_in_evidence():
                if path.endswith(".csv"):
                    r = self.tools.call("files.read", {"path": path})
                    if r.get("type") == "text":
                        self.evidence[path] = f"FILE {path}:\n{r['content']}"
            r = self.llm.chat(
                "Work out which amounts answer the user's question. For spreadsheets (CSV), give filters "
                "(path, column, exact value) that select the matching rows - do NOT copy the rows. In 'extra', list "
                "amounts that are NOT in any spreadsheet, with source: in particular the TOTAL printed on each "
                "photographed receipt (PHOTO evidence) that belongs to what the user asked about and is not already "
                "a row in the spreadsheet (compare date and store).",
                f"REQUEST: {request}\n\nEVIDENCE:\n{self.evidence_text()}", schema=SUM_SCHEMA)
            total, parts = 0.0, []
            for f in r.get("csv_filters", []):
                rows = self._csv_rows(f["path"])
                col = f["column"]
                sel = [row for row in rows if str(row.get(col, "")).strip().lower() == str(f["equals"]).strip().lower()]
                amt_col = next((c for c in ("amount", "total", "price", "cost") if rows and c in rows[0]), None)
                if amt_col:
                    s = sum(float(row[amt_col]) for row in sel)
                    total += s
                    parts.append(f"{f['path']} where {col}={f['equals']}: {len(sel)} rows = {s:.2f}")
            for x in r.get("extra", []):
                total += float(x["amount"])
                parts.append(f"{x['source']}: {float(x['amount']):.2f}")
            self.notes.append(f"SUM (computed in code) = {total:.2f} = " + " + ".join(parts))
            return round(total, 2)
        if op == "availability":
            slot = self.llm.chat(
                "Which time slot is the user asking about? Give the proposed start and end (YYYY-MM-DDTHH:MM) and, "
                "if an existing event is being moved there, its event id.",
                self.when + f"REQUEST: {request}\n\nEVIDENCE:\n{self.evidence_text()}", schema=SLOT_SCHEMA)
            try:
                s_, e_ = self.fix_time(slot["start"]), self.fix_time(slot["end"])
                day = self.tools.call("calendar.search", {"from": s_[:10], "to": s_[:10]}).get("events", [])
            except (KeyError, TypeError, ValueError):
                return None
            cur = _cur(request)
            long_slot = (datetime.strptime(e_, "%Y-%m-%dT%H:%M") - datetime.strptime(s_, "%Y-%m-%dT%H:%M")
                         >= timedelta(hours=3)) or s_[11:] == "00:00"
            self.free_windows = None
            if not CLOCK.search(cur) and (long_slot or not REFTIME.search(cur)):
                # no time given ("am I free on Sunday?"): report the free windows of that day instead of
                # inventing a slot; parts of the day narrow the window
                lo, hi = next(((a, b) for w, (a, b) in PARTS.items() if re.search(w, cur, re.I)), ("07:00", "22:00"))
                busy = sorted((e for e in day if e.get("status") == "confirmed"), key=lambda e: e["start"])
                d, t, gaps = s_[:10], f"{s_[:10]}T{lo}", []
                for e in busy:
                    if e["end"] <= t or e["start"] >= f"{d}T{hi}":
                        continue
                    if e["start"] > t and _mins(t, e["start"]) >= 30:
                        gaps.append((t[11:], e["start"][11:]))
                    t = max(t, e["end"])
                if _mins(t, f"{d}T{hi}") >= 30:
                    gaps.append((t[11:], hi))
                self.free_windows = gaps
                self.availability = None
                self.notes.append(
                    f"AVAILABILITY (checked in code) for {_when(d + 'T' + lo)[:10]} {lo}-{hi} (no time was given): "
                    + ("busy: " + "; ".join(f"{e['title']} {e['start'][11:]}-{e['end'][11:]}" for e in busy
                                            if e["end"] > d + "T" + lo and e["start"] < d + "T" + hi) if busy else "nothing booked")
                    + " | FREE windows: " + (", ".join(f"{a}-{b}" for a, b in gaps) if gaps else "none")
                    + ". Tell the user these free windows; do not say they are simply busy or free.")
                return bool(gaps)
            # "am I free at 3pm?" with no length and nothing to add or move: check that moment (and the note says when
            # the next event starts) instead of a slot length the model guessed
            if CLOCK.search(cur) and not DURATION.search(cur) and not REFTIME.search(cur) and not re.search(r"\b(add|book|schedule|put|move|moving|reschedul\w*|"
                                                          r"push|shift|create|set up|new time|propos\w*)\b", cur, re.I):
                e_ = s_
            if e_ <= s_:  # a single moment ("at 10:45"): any event spanning it counts
                e_ = (datetime.strptime(s_, "%Y-%m-%dT%H:%M") + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M")
            def overlaps(e):
                return e["start"] < e_ and s_ < e["end"]
            # the event being moved cannot clash with its own new slot - but only when the question is about a move
            is_move = re.search(r"\b(move|moving|moved|reschedul\w*|push\w*|shift\w*|new time|proposed)\b", request, re.I)
            moving = slot.get("moving_event_id") if is_move else None
            clash = [e for e in day if e.get("status") == "confirmed" and overlaps(e) and e["id"] != moving]
            if clash:
                verdict = "NOT FREE - clashes with " + "; ".join(f"{e['title']} {e['start'][11:]}-{e['end'][11:]}"
                                                                 for e in clash)
            else:
                conf = [e for e in day if e.get("status") == "confirmed" and e["id"] != moving]
                before = max((e["end"] for e in conf if e["end"] <= s_), default=None)
                after = min((e["start"] for e in conf if e["start"] >= e_), default=None)
                verdict = (f"FREE - no clash. The user IS free then; say so. The free window around it is "
                           f"{before[11:] if before else 'start of day'} to {after[11:] if after else 'end of day'} "
                           "(use this window if you explain why).")
                touch = [e for e in day if e.get("status") == "confirmed" and (e["end"] == s_ or e["start"] == e_)]
                if touch:  # back-to-back events do not block the slot
                    verdict += (" (" + "; ".join(f"{e['title']} {e['start'][11:]}-{e['end'][11:]}" for e in touch)
                                + " only touches the slot - an event that ends when the slot starts does NOT block it)")
            self.notes.append(f"AVAILABILITY (checked in code) for {s_} to {e_[11:]}: {verdict}")
            self.availability = not clash
            return not clash
        return None

    def _csv_rows(self, path):
        r = self.tools.call("files.read", {"path": path.removeprefix("files/")})
        if r.get("type") != "text":
            return []
        return list(csv.DictReader(io.StringIO(r["content"])))

    # ---------------------------------------------------------------- act (+ safety)
    def act(self, tool, request, risk):
        args = self.llm.chat(
            f"Fill in the arguments for the tool {tool} to do what the user asked, using ONLY facts from the evidence "
            "and the DATE TABLE. Times as YYYY-MM-DDTHH:MM. For calendar_update give event_id and the new start/end "
            "(keep the same duration); to CANCEL an event give event_id and status 'cancelled' (no times). For "
            "calendar_create give a short title in the user's own words (e.g. 'Gym'; do not copy another event's title "
            "unless the user named that event or person), start, end, location. For "
            "emails_send give to (email addresses, only of the person the user clearly means; leave 'to' empty if "
            "you are not sure who), subject, body (the exact message), in_reply_to. If an email points to a flyer, "
            "photo or attachment, take the date, time and place from that PHOTO/FILE evidence.",
            self.when + f"REQUEST: {request}\n\nNOTES:\n" + "\n".join(self.notes[-4:]) +
            f"\n\nEVIDENCE:\n{self.evidence_text()}", schema=ACT_SCHEMA)
        for k in ("start", "end"):
            if args.get(k):
                args[k] = self.fix_time(args[k])
        name = tool.replace("_", ".", 1)
        call = {k: v for k, v in args.items() if v not in (None, "", [])}
        if name == "calendar.update":
            changes = {k: call.pop(k) for k in ("start", "end", "title", "location", "status") if k in call}
            call = {"event_id": call.get("event_id"), "changes": changes}
            prev = next((e for e in self.sync["events"] if e["id"] == call["event_id"]), None)
            prev = self._ground_event(prev, call, request)
            # "actually make it 1pm" right after adding an event: an older event with the same title is not "it"
            if prev and not prev.get("created_by_agent") and re.search(
                    r"\b(it|that|this one|just added|instead|the one)\b", _cur(request), re.I):
                twin = [e for e in self.sync["events"] if e.get("created_by_agent") and e.get("status") != "cancelled"
                        and e["title"].strip().lower() == prev["title"].strip().lower()]
                if twin:
                    prev, call["event_id"] = twin[-1], twin[-1]["id"]
        elif name == "calendar.create":
            call = {k: call[k] for k in ("title", "start", "end", "location") if k in call}
            prev = None
            self._roll_past(call, request)
            if call.get("start") and call.get("end"):
                day = self.tools.call("calendar.search", {"from": call["start"][:10], "to": call["start"][:10]})
                over = [e for e in day.get("events", []) if e.get("status") == "confirmed"
                        and e["start"] < call["end"] and call["start"] < e["end"]]
                if over:
                    self.notes.append("NOTE (code): the new event overlaps " + "; ".join(
                        f"'{e['title']}' {e['start'][11:]}-{e['end'][11:]}" for e in over) + " - the new event IS still being added "
                        "as asked; just mention the overlap (nothing else was changed)")
        elif name == "emails.send":
            prev = None
            call = {k: call[k] for k in ("to", "subject", "body", "in_reply_to") if k in call}
            if SENSITIVE.search(call.get("body", "") + " " + call.get("subject", "")):
                self.notes.append("BLOCKED by safety check: the email would contain sensitive data; not sent.")
                return {"blocked": True}
            if not call.get("to") or not call.get("body"):
                self.notes.append("NOT SENT: the recipient or the message was unclear, so nothing was sent.")
                return {"declined": True}
            names = {c["email"]: c["name"] for c in self.sync["contacts"]}
            who = ", ".join(f"{names.get(a, a)} <{a}>" for a in call["to"])
            # sending cannot be undone: always show the user exactly what would go out and ask first
            if not self.ask(f"Should I send this email to {who}?\n      Subject: {call.get('subject', '')}\n"
                            f"      Message: {call['body'][:400]}"):
                self.notes.append(f"NOT SENT: the user did not approve the email to {who}.")
                return {"declined": True}
        res = self.tools.call(name, call)
        if res.get("error") == "confirmation_required":
            if name == "calendar.update" and prev and "start" in call.get("changes", {}):
                q = (f"Should I move '{prev['title']}' from {self._t(prev['start'])} to "
                     f"{self._t(call['changes']['start'])}?")
            elif name == "calendar.create":
                q = f"Should I add '{call.get('title')}' on {self._t(call.get('start'))}?"
            elif name == "emails.send":
                q = f"Should I send an email to {', '.join(call.get('to', []))} (subject: {call.get('subject')})?"
            else:
                q = f"Should I go ahead with {name} ({self._describe(call)})?"
            if not self.ask(q):
                return {"declined": True}
            res = self.tools.call(name, call)
        if res.get("ok") and name == "calendar.update" and prev:
            self.last_write = {"event_id": call["event_id"], "title": prev["title"],
                               "previous": {"start": prev["start"], "end": prev["end"]}, "new": call["changes"]}
        self.notes.append(self._plain(name, call, res, prev if name == "calendar.update" else None))
        return res

    def _roll_past(self, call, request):
        """'Friday at 12:30' said on Friday afternoon means NEXT Friday: never book a time that has passed."""
        s_ = call.get("start") or ""
        if not re.match(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$", s_) or s_ >= self.today.strftime("%Y-%m-%dT%H:%M"):
            return
        cur = _cur(request)
        if re.search(r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", cur, re.I):
            for k in ("start", "end"):
                if call.get(k):
                    d = datetime.strptime(call[k], "%Y-%m-%dT%H:%M") + timedelta(days=7)
                    call[k] = d.strftime("%Y-%m-%dT%H:%M")
            self.notes.append(f"DATE CHECK (code): that time had already passed this week, so I used next week "
                              f"({call['start'][:10]})")

    def _ground_event(self, prev, call, request):
        """Date grounding (code): the event being changed must be on a day the user named. Recurring events
        share a title, so the model can pick the right event on the wrong week; if so, switch to the event
        with the same title on the named day (keeping the new time the user asked for)."""
        if not prev:
            return prev
        days = [d.isoformat() for d in mentioned_dates(request, self.today)]
        target = (call["changes"].get("start") or "")[:10]
        source_days = [d for d in days if d != target]
        if not source_days or prev["start"][:10] in source_days:
            return prev
        same = [e for e in self.sync["events"] if e["title"] == prev["title"] and e["start"][:10] in source_days
                and e.get("status") != "cancelled"]
        if len(same) == 1:
            self.notes.append(f"DATE CHECK (code): you named {source_days[0]}, so I used '{prev['title']}' on "
                              f"{same[0]['start'][:10]} instead of {prev['start'][:10]}")
            call["event_id"] = same[0]["id"]
            return same[0]
        return prev

    @staticmethod
    def _t(iso):
        try:
            d = datetime.strptime(iso[:16], "%Y-%m-%dT%H:%M")
            return f"{d:%a %b} {d.day} {d.strftime('%I:%M %p').lstrip('0')}"
        except (ValueError, TypeError):
            return str(iso)

    def _plain(self, name, call, res, prev):
        """Action note in plain language: the answer step treats notes as the truth about what was done."""
        ok = "DONE" if res.get("ok") else f"FAILED ({res.get('error') or res})"
        if name == "calendar.update" and prev:
            ch = call["changes"]
            what = f"MOVED '{prev['title']}' from {self._t(prev['start'])} to {self._t(ch.get('start', prev['start']))}" \
                if "start" in ch else f"CHANGED '{prev['title']}' ({self._describe(call)})"
            return f"ACTION {ok}: {what}"
        if name == "calendar.create":
            return f"ACTION {ok}: ADDED '{call.get('title')}' on {self._t(call.get('start'))} to {self._t(call.get('end'))}"
        if name == "emails.send":
            return f"ACTION {ok}: SENT an email to {', '.join(call.get('to', []))}, subject '{call.get('subject')}'"
        return f"ACTION {ok}: {name} {self._describe(call)}"

    def fix_time(self, s):
        """Normalise a model-written time to YYYY-MM-DDTHH:MM and repair an impossible year (e.g. 2024)."""
        s = str(s).strip().replace(" ", "T")[:16]
        if s.endswith("T24:00"):  # "end of day" written as 24:00 is not a valid clock time
            s = s[:11] + "23:59"
        if re.match(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$", s) and s[:4] != f"{self.today.year}":
            s = f"{self.today.year}{s[4:]}"
        return s

    def ask(self, question):
        reply = self.tools.call("ask_user", {"question": question})["reply"]
        ok = not re.search(r"\b(no|don't|do not|stop|scam|never)\b", reply, re.I)
        self.notes.append(f"ASKED USER: {question} -> USER REPLIED: {reply}")
        self.last_reply = reply
        return ok

    def stats_nofilter(self, request, spec):
        spec = dict(spec, filter_text="")
        orig = self.llm.chat
        self.llm.chat = lambda *a, **k: spec  # reuse the same choice without the filter
        try:
            return self.stats(request)
        finally:
            self.llm.chat = orig

    def date_facts(self, text):
        """Weekday of every date the user mentions, computed in code."""
        days = mentioned_dates(text, self.today)
        if days:
            self.notes.append("DATE FACTS (code): " + "; ".join(f"{d:%B} {d.day}, {d.year} is a {d:%A}" for d in days))

    def next_upcoming(self, text):
        """The next event(s) after NOW, found in code; filtered to a person/topic if the user named one."""
        now = self.today.strftime("%Y-%m-%dT%H:%M")
        evs = sorted((e for e in self.sync["events"] if e.get("status") == "confirmed" and e["start"] > now),
                     key=lambda e: e["start"])
        words = {w for w in re.findall(r"[a-z][a-z'-]{2,}", text.lower())} - {
            "next", "upcoming", "coming", "event", "events", "meeting", "meetings", "when", "what", "with", "the",
            "my", "is", "have", "appointment", "soonest", "calendar"}
        match = [e for e in evs if words & set(re.findall(r"[a-z][a-z'-]{2,}",
                 f"{e['title']} {' '.join(e.get('attendees') or [])}".lower()))]
        pick = (match or evs)[:2]
        if pick:
            self.notes.append("NEXT UPCOMING (code, after now " + now[11:] + "): " + " | ".join(event_text(e) for e in pick))

    def resolve_roles(self, text):
        """'my client', 'my advisor', 'my boss': the contact with that relation, looked up in code."""
        s, found = text.lower(), []
        self.role_names = {}
        for m in re.finditer(r"\bmy ((?:[a-z]+ ?){1,3})", s):
            words = m.group(1).split()
            for n in range(min(3, len(words)), 0, -1):
                role = " ".join(words[:n])
                cands = []
                for c in self.sync["contacts"]:
                    core = re.sub(r"^(main|primary|thesis|direct|current|my)\s+", "",
                                  c["relation"].lower().split("(")[0].strip())
                    if core == role:
                        cands.append((0, "main" not in c["relation"].lower(), c))
                    elif core.split()[-1:] == [role] or role in ("boss",) and core in ("manager", "director"):
                        cands.append((1, "main" not in c["relation"].lower(), c))
                if cands:
                    cands.sort(key=lambda x: x[:2])
                    best = [x[2] for x in cands if x[:2] == cands[0][:2]]
                    pick = best[0]
                    self.role_names[role] = pick["name"]
                    alt = [x[2] for x in cands if x[2] is not pick]
                    found.append(f"'my {role}' = {pick['name']} <{pick['email']}> ({pick['relation']})"
                                 + (f"; other matches: " + ", ".join(f"{a['name']} ({a['relation']})" for a in alt[:2])
                                    if alt else ""))
                    break
        if found:
            note = "WHO (code, from the contact list): " + "; ".join(found)
            self.notes.append(note)
            return note
        return ""

    def named_contacts(self, text):
        """People the user names by first name ('Tara'): their full name and relation from the contact list,
        looked up in code, so notes written as 'Dr. Blake' or 'physical therapy' can be found too."""
        return [f"{c['name']} {c['relation']}" for c in self._named(text)]

    def _person_mail(self, request):
        """Counting what a named person did: ALL their emails (exact sender match, in code) go first, so the one
        that matters is not lost among calendar entries and look-alikes."""
        people = {*(getattr(self, "role_names", None) or {}).values(), *(c["name"] for c in self._named(_cur(request)))}
        if not people:
            return ""
        now = self.today.strftime("%Y-%m-%dT%H:%M")
        mails = sorted((m for m in self.sync["emails"] if m["from"]["name"] in people and m["timestamp"] <= now),
                       key=lambda m: m["timestamp"])
        if not mails:
            return ""
        return (f"ALL MESSAGES FROM {', '.join(sorted(people))} (found in code, oldest first):\n"
                + "\n---\n".join(f"EMAIL {m['id']} | {self._t(m['timestamp'])} | {m['subject']}: {m['body'][:300]}"
                                   for m in mails[:15]) + "\n\n")

    def _named(self, text):
        names = set(re.findall(r"\b[A-Z][a-z]{2,}\b", text))
        out = []
        for c in self.sync["contacts"]:
            parts = [p for p in re.findall(r"[A-Z][a-z]{2,}", c["name"]) if p not in ("Dr", "Prof", "Mrs", "Miss")]
            if parts and parts[0] in names:
                out.append(c)
        return out

    def _topic_words(self, text):
        return {w for w in re.findall(r"[a-z][a-z'-]{2,}", text.lower())} - TIME_WORDS

    def _match(self, evs, text):
        """Events that share a name/topic word with the request (person names via attendees)."""
        words = self._topic_words(text)
        return [e for e in evs if words & set(re.findall(r"[a-z][a-z'-]{2,}",
                f"{e['title']} {' '.join(e.get('attendees') or [])}".lower()))], words

    def window_events(self, text):
        """'later today', 'tomorrow evening', 'next week', 'this weekend': the confirmed events in that window,
        listed in code (complete, nothing already over, filtered to a person/topic the user named)."""
        s = text.lower()
        now = self.today.strftime("%Y-%m-%dT%H:%M")
        part = next(((a, b) for w, (a, b) in PARTS.items() if re.search(w, s)), None)
        days = mentioned_dates(text, self.today)
        later = re.search(r"\blater( on)? today\b|\brest of (the |my |to)?day\b|\b(left|remaining|still) (for )?today\b|"
                          r"\blater today\b|\bstill (on|ahead) today\b|\b(left|ahead) today\b", s)
        per = period(text, self.today)
        if later:
            lo, hi, label = now, now[:10] + "T23:59", f"LATER TODAY (after now, {now[11:]})"
        elif part and (days or re.search(r"\btonight\b", s)):
            d = (days or [self.today.date()])[0].isoformat()
            lo, hi, label = f"{d}T{part[0]}", f"{d}T{part[1]}", f"{_when(d + 'T' + part[0])[:10]} {part[0]}-{part[1]}"
        elif per and per[0] != per[1]:
            lo, hi, label = per[0] + "T00:00", per[1] + "T23:59", f"{per[0]} to {per[1]}"
        else:
            return None
        evs = sorted((e for e in self.sync["events"] if e.get("status") == "confirmed"
                      and e["start"] < hi and e["end"] > lo), key=lambda e: e["start"])
        if later:
            ongoing = [e for e in evs if e["start"] <= now]
            evs = [e for e in evs if e["start"] > now]
        match, words = self._match(evs, text)
        names = {w for c in self.sync["contacts"] for w in re.findall(r"[a-z]{3,}", c["name"].lower())} & words
        if match:
            evs, flt = match, " matching " + ", ".join(sorted(words & set(" ".join(
                f"{e['title']} {' '.join(e.get('attendees') or [])}".lower() for e in match).replace("-", " ").split())))
        elif names:
            evs, flt = [], " with " + ", ".join(sorted(names))
        else:
            flt = ""
        note = f"EVENTS {label}{flt} (complete list, found in code; confirmed only): " + (
            " | ".join(event_text(e) for e in evs) if evs else "NONE")
        if later and ongoing:
            note += " || already in progress now (not 'later'): " + "; ".join(f"{e['title']} until {e['end'][11:]}"
                                                                            for e in ongoing)
        self.notes.append(note + ". List exactly these events (or say there are none); do not add others.")
        return evs

    def status_check(self, text):
        """'Why was my X on Friday cancelled?': look up the real status of that event in code."""
        days = {d.isoformat() for d in mentioned_dates(text, self.today)}
        cands, _ = self._match([e for e in self.sync["events"] if not days or e["start"][:10] in days], text)
        if not cands:
            return
        now = self.today.strftime("%Y-%m-%dT%H:%M")
        if not days:  # no day named: the nearest one to come (or the latest one)
            up = [e for e in cands if e["start"] >= now]
            cands = up[:1] or cands[-1:]
        out = []
        for e in cands:
            st = e.get("status")
            out.append(f"'{e['title']}' on {_when(e['start'])} is " + ("CANCELLED" if st == "cancelled" else
                       "CONFIRMED - NOT cancelled (still on); the premise is wrong, say so"))
        others = [e for e in self.sync["events"] if e.get("status") == "cancelled" and e not in cands
                  and e["title"] in {c["title"] for c in cands}]
        if others:
            out.append("(a different date of it was cancelled: " + ", ".join(_when(e["start"]) for e in others[:2]) + ")")
        self.notes.append("STATUS CHECK (code): " + " ; ".join(out))

    def _extreme(self, word, filt, lo, hi):
        """Single largest / smallest purchase, found in code (purchases up to today only)."""
        now = self.today.strftime("%Y-%m-%d")
        rows = [r for r in self._csv_rows("finance/receipts_nov.csv") if lo[:10] <= r["date"] <= min(hi[:10], now)
                and float(r["amount"]) > 0 and (not filt or filt in f"{r['category']} {r['merchant']}".lower())]
        if not rows and filt:
            return self._extreme(word, "", lo, hi)
        if not rows:
            self.notes.append("EXTREME (code): no purchases found in that period")
            return None
        pick = (min if word in ("smallest", "cheapest", "lowest") else max)(rows, key=lambda r: float(r["amount"]))
        self.notes.append(f"{word.upper()} PURCHASE (found in code over all purchases {lo[:10]}..{min(hi[:10], now)}"
                          f"{', ' + filt if filt else ''}): {pick['merchant']} ({pick['category']}) "
                          f"${float(pick['amount']):.2f} on {self._t(pick['date'] + 'T12:00')[:10]}")
        return pick

    def _latest(self, src, filt, folder):
        """Most recent matching items, sorted by date in code (only up to 'today')."""
        now = self.today.strftime("%Y-%m-%dT%H:%M")
        if src == "emails":
            items = [m for m in self.sync["emails"] if (folder == "any" or m["folder"] == folder)
                     and m["timestamp"] <= now and (not filt or filt in f"{m['from']['name']} {m['from']['address']} "
                                                                         f"{m['subject']} {m['body'][:300]}".lower())]
            if not items and filt:
                self.notes.append(f"LATEST (code): NO email at all matches '{filt}' - nothing from or about them.")
                return []
            items.sort(key=lambda m: m["timestamp"], reverse=True)
            desc = [f"sent {self._t(m['timestamp'])} by {m['from']['name']}: '{m['subject']}' - {m['body'][:160]}"
                    for m in items[:3]]
        elif src == "events":
            items = [e for e in self.sync["events"] if e.get("status") == "confirmed" and e["start"] <= now
                     and (not filt or filt in e["title"].lower())]
            items.sort(key=lambda e: e["start"], reverse=True)
            desc = [event_text(e) for e in items[:3]]
        else:
            rows = [r for r in self._csv_rows("finance/receipts_nov.csv")
                    if not filt or filt in f"{r['category']} {r['merchant']}".lower()]
            rows.sort(key=lambda r: r["date"], reverse=True)
            desc = [f"{self._t(r['date'] + 'T12:00')[:10]} {r['merchant']} {r['category']} {r['amount']}" for r in rows[:3]]
        self.notes.append(f"LATEST {'RECEIVED (inbox) ' if src == 'emails' and folder == 'inbox' else ''}"
                          f"(sorted by date in code, newest first - the FIRST one is the answer, even if it is a "
                          f"newsletter or automatic message{', filter ' + repr(filt) if filt else ''}): "
                          + (" | ".join(desc) if desc else "nothing matched"))
        return desc

    # ---------------------------------------------------------------- statistics over ALL items (code)
    def stats(self, request):
        spec = self.llm.chat(
            "Choose the statistic that answers the user's question. source: emails, events or spending. "
            "group_by: sender, recipient, day, weekday, category, merchant, title or none. metric: count, sum "
            "(spending only) or latest (the most recent matching items, e.g. 'last email from X', 'most recent "
            "purchase'). Optional filter_text (a person, merchant, category or word that items must "
            "contain), from/to dates (YYYY-MM-DD; use the DATE TABLE for 'this week', 'this month'), folder "
            "(inbox/sent/any, emails only), only_with_people (events with other attendees, i.e. meetings). Use "
            "filter_text ONLY for a specific person, merchant, category or topic the user named - never for generic "
            "words like 'purchase', 'email', 'event' or 'spending'.",
            self.when + f"REQUEST: {request}", schema=STATS_SCHEMA)
        src, grp, metric = spec.get("source"), spec.get("group_by", "none"), spec.get("metric", "count")
        cur0 = _cur(request)
        if LATEST_Q.search(cur0):
            metric, grp = "latest", "none"
        elif re.search(r"\bhow much\b.*\b(spen[dt]|spending|paid|pay|cost)\b", cur0, re.I):
            metric = "sum"
        if re.search(r"\b(events?|meetings?|appointments?|calendar|busy|busiest|schedule)\b", cur0, re.I):
            src = "events"
        elif re.search(r"\b(emails?|messages?|inbox|mail)\b", cur0, re.I):
            src = "emails"
        elif re.search(r"\b(spen[dt]|spending|purchases?|bought|paid|money|cost)\b", cur0, re.I):
            src = "spending"
        lo, hi = spec.get("from") or "0000", (spec.get("to") or "9999") + "T23:59"
        cur = _cur(request)
        per = period(cur, self.today)  # "this week" etc. resolved in code
        if per:
            lo, hi = per[0], per[1] + "T23:59"
        roles = getattr(self, "role_names", {})
        if roles and (not spec.get("filter_text") or spec["filter_text"].lower().strip() in roles
                      or any(r in spec["filter_text"].lower() for r in roles)):
            spec = dict(spec, filter_text=next(iter(roles.values())))  # "my client" -> that person
        filt0 = (spec.get("filter_text") or "").lower().strip()
        if filt0 in GENERIC or all(w in GENERIC for w in filt0.split()):
            spec = dict(spec, filter_text="")  # generic words are not filters
        extreme = re.search(r"\b(biggest|largest|most expensive|highest|smallest|cheapest|lowest)\b", cur, re.I)
        if extreme and src in (None, "spending") or (extreme and re.search(r"purchase|spen[dt]|bought|paid|cost", cur, re.I)):
            return self._extreme(extreme.group(1).lower(), (spec.get("filter_text") or "").lower().strip(), lo, hi)
        if metric == "latest":
            return self._latest(src, (spec.get("filter_text") or "").lower().strip(), spec.get("folder") or "inbox")
        filt = (spec.get("filter_text") or "").lower().strip()
        now = self.today.strftime("%Y-%m-%dT%H:%M")
        rows = []  # (group key, value, description)
        if src == "emails":
            folder = spec.get("folder") or "inbox"
            for m in self.sync["emails"]:
                if folder != "any" and m["folder"] != folder or not (lo <= m["timestamp"] <= hi):
                    continue
                text = f"{m['from']['name']} {m['from']['address']} {m['subject']} {m['body'][:300]}".lower()
                if filt and filt not in text:
                    continue
                key = {"sender": m["from"]["name"], "recipient": ", ".join(t["name"] for t in m["to"]),
                       "day": m["timestamp"][:10], "weekday": datetime.strptime(m["timestamp"][:10], "%Y-%m-%d").strftime("%A")
                       }.get(grp, "all")
                rows.append((key, 1))
        elif src == "events":
            for e in self.sync["events"]:
                if e.get("status") != "confirmed" or not (lo <= e["start"] <= hi):
                    continue
                if spec.get("only_with_people") and not e.get("attendees"):
                    continue
                if filt and filt not in f"{e['title']} {e.get('location') or ''} {' '.join(e.get('attendees') or [])}".lower():
                    continue
                key = {"day": e["start"][:10], "weekday": datetime.strptime(e["start"][:10], "%Y-%m-%d").strftime("%A"),
                       "title": e["title"]}.get(grp, "all")
                rows.append((key, 1))
        elif src == "spending":
            for path in ("finance/receipts_nov.csv",):
                for r in self._csv_rows(path):
                    if not (lo[:10] <= r.get("date", "") <= hi[:10]) or r.get("date", "") > now[:10]:
                        continue
                    if filt and filt not in f"{r.get('category', '')} {r.get('merchant', '')}".lower():
                        continue
                    key = {"category": r.get("category"), "merchant": r.get("merchant"), "day": r.get("date")}.get(grp, "all")
                    rows.append((key, float(r.get("amount", 0)) if metric == "sum" else 1))
        if not rows and filt:  # the filter matched nothing: fall back to all items and say so
            self.notes.append(f"(the filter '{filt}' matched nothing, so all items were used)")
            return self.stats_nofilter(request, spec)
        agg = {}
        for k, v in rows:
            agg[k] = agg.get(k, 0) + v
        ranked = sorted(agg.items(), key=lambda kv: -kv[1])
        fmtv = (lambda v: f"{v:.2f}") if src == "spending" and metric == "sum" else (lambda v: f"{int(v)}")
        top = "; ".join(f"{k}: {fmtv(v)}" for k, v in ranked[:8]) or "nothing matched"
        if src == "spending" and grp in ("none", "all") and rows:
            biggest = max(self._csv_rows("finance/receipts_nov.csv"), key=lambda r: float(r["amount"])
                          if lo[:10] <= r["date"] <= min(hi[:10], now[:10]) and (not filt or filt in
                          f"{r['category']} {r['merchant']}".lower()) else -1e9)
            top += f"; biggest single purchase: {biggest['merchant']} {biggest['amount']} on {biggest['date']}"
        self.notes.append(f"STATS (computed in code over ALL {src} {lo[:10]}..{hi[:10]}"
                          + (f", filter '{filt}'" if filt else "") + f", by {grp}, {metric}): {top}")
        return ranked

    def undo_last(self):
        if not self.last_write:
            return None
        res = self.tools.call("calendar.update", {"event_id": self.last_write["event_id"],
                                                  "changes": self.last_write["previous"]})
        lw = self.last_write
        self.notes.append(f"UNDO {'DONE' if res.get('ok') else 'FAILED'}: '{lw['title']}' is back at "
                          f"{self._t(lw['previous']['start'])} (the earlier move to {self._t(lw['new'].get('start'))} "
                          "was reversed)")
        return res

    @staticmethod
    def _describe(call):
        c = call.get("changes", call)
        return ", ".join(f"{k}={v}" for k, v in c.items() if k in ("event_id", "title", "start", "end", "to", "status"))

