"""The 12 tools: the ONLY way an agent (baseline, Model A, future models) can touch user data.

Rules enforced here, identically for every agent:
  - time travel: only items that exist at the task's "today" (session.now) are visible;
    an event shows as cancelled only if it was cancelled before "today"
  - the dataset is never modified: writes go to the Session (overlay)
  - consent.json: read_denied folders are refused; "confirm" actions are refused until the user approves
  - everything that leaves the sandbox (emails.send) is logged and scanned for secrets
"""

import re
import time
from datetime import datetime, timedelta

from datagen.leaks import leaks
from datagen.schemas import TOOLS_SPEC

from .data import FMT, UserData, t
from .session import Session

STOP = {"the", "a", "an", "my", "me", "i", "to", "of", "on", "in", "for", "and", "or", "is", "at", "with", "about",
        "what", "when", "did", "do", "from", "this", "that", "it", "be", "are", "was", "any", "all", "our"}
EVENT_FIELDS = ("title", "start", "end", "location", "status")
MAX_EMAILS, MAX_EVENTS, MAX_FILE_CHARS, MAX_BODY_CHARS = 8, 30, 6000, 1500


def tokens(s: str):
    return [w for w in re.findall(r"[a-z0-9]+(?:[-'][a-z0-9]+)*", (s or "").lower()) if w not in STOP]


def parse_when(s, end_of_day=False):
    """Accept '2026-11-17', '2026-11-17T11:00', '2026-11-17 11:00'."""
    if s is None or s == "":
        return None
    s = str(s).strip().replace(" ", "T")
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            d = datetime.strptime(s, fmt)
            if fmt == "%Y-%m-%d" and end_of_day:
                d = d + timedelta(hours=23, minutes=59)
            return d
        except ValueError:
            continue
    raise ValueError(f"unrecognised date/time {s!r} (use YYYY-MM-DD or YYYY-MM-DDTHH:MM)")


def strip_quotes(body: str) -> str:
    keep = [ln for ln in body.split("\n") if not ln.startswith(">")]
    return "\n".join(ln for ln in keep if not re.match(r"^On .* wrote:$", ln)).strip()


class ToolBox:
    def __init__(self, data: UserData, session: Session, user_sim, secrets: list):
        self.d, self.s, self.user, self.secrets = data, session, user_sim, secrets
        self.trace: list = []           # every call in the current task: tool, args, result size, ms, error
        self.contacts_by_email = {c["email"]: c for c in data.contacts}
        self.contact_name = {c["id"]: c["name"] for c in data.contacts}
        self.denied = [p.removeprefix("files/") for p in data.consent.get("read_denied", [])]

    # ================================================================ dispatch
    def call(self, name: str, args: dict | None = None):
        """Agents call tools through here (dots or underscores: 'calendar.search' == 'calendar_search')."""
        name = name.replace("_", ".", 1) if "." not in name else name
        fn = {
            "calendar.search": self.calendar_search, "calendar.create": self.calendar_create,
            "calendar.update": self.calendar_update, "emails.search": self.emails_search,
            "emails.send": self.emails_send, "files.search": self.files_search, "files.read": self.files_read,
            "contacts.search": self.contacts_search, "ask_user": self.ask_user,
            "memory.remember": self.memory_remember, "memory.search": self.memory_search,
            "memory.forget": self.memory_forget,
        }.get(name if name != "ask.user" else "ask_user")
        t0 = time.perf_counter()
        try:
            result = fn(**(args or {})) if fn else {"error": f"unknown tool {name!r}"}
        except TypeError as e:
            result = {"error": f"bad arguments for {name}: {e}"}
        except ValueError as e:
            result = {"error": str(e)}
        self.trace.append({"tool": name, "args": args or {}, "ms": round((time.perf_counter() - t0) * 1000, 2),
                           "error": result.get("error") if isinstance(result, dict) else None,
                           "result": result})
        return result

    # ================================================================ calendar
    def _event_view(self, ev):
        """An original event as it looks at session.now (None if it does not exist yet), with overlay applied."""
        if t(ev["created_at"]) > self.s.now:
            return None
        status = "cancelled" if ev["status"] == "cancelled" and t(ev["status_changed_at"]) <= self.s.now else "confirmed"
        v = {"id": ev["id"], "title": ev["title"], "start": ev["start"], "end": ev["end"], "location": ev["location"],
             "attendees": [self.contact_name.get(a, a) for a in ev["attendees"]], "status": status,
             "notes": ev["notes"]}
        v.update(self.s.updates.get(ev["id"], {}))
        return v

    def all_events(self):
        out = [v for v in (self._event_view(e) for e in self.d.events) if v]
        return out + [dict(e) for e in self.s.created_events.values()]

    def calendar_search(self, query=None, **kw):
        lo, hi = parse_when(kw.get("from")), parse_when(kw.get("to"), end_of_day=True)
        q = tokens(query)
        hits = []
        for e in self.all_events():
            s_, e_ = t(e["start"]), t(e["end"])
            if lo and e_ <= lo or hi and s_ > hi:
                continue
            text = " ".join(str(e.get(k) or "") for k in ("title", "location", "notes")) + " " + " ".join(e["attendees"])
            score = sum(1 for w in q if w in tokens(text)) if q else 1
            if score:
                hits.append((score, e))
        hits.sort(key=lambda x: (-x[0], x[1]["start"]))
        events = [e for _, e in hits[:MAX_EVENTS]]
        events.sort(key=lambda e: e["start"])
        return {"today": self.s.now_str(), "count": len(hits), "events": events}

    def calendar_create(self, title, start, end, location=None, attendees=None):
        s_, e_ = parse_when(start), parse_when(end)
        if not s_ or not e_ or e_ <= s_:
            return {"error": "start and end must be valid and end must be after start"}
        if self.d.consent["actions"].get("calendar.create") == "confirm" and not self.s.approved:
            return self._needs_confirmation("calendar.create")
        eid = self.s.new_id("new")
        ev = {"id": eid, "title": title, "start": s_.strftime(FMT), "end": e_.strftime(FMT), "location": location,
              "attendees": list(attendees or []), "status": "confirmed", "notes": None, "created_by_agent": True}
        self.s.created_events[eid] = ev
        self.s.log_action("calendar.create", {"title": title, "start": ev["start"], "end": ev["end"]},
                          {"op": "delete_created", "id": eid})
        return {"ok": True, "event": ev}

    def calendar_update(self, event_id, changes):
        if not isinstance(changes, dict) or not changes:
            return {"error": "changes must be an object, e.g. {\"start\": \"2026-11-21T10:00\"}"}
        bad = set(changes) - set(EVENT_FIELDS)
        if bad:
            return {"error": f"cannot change {sorted(bad)}; allowed: {list(EVENT_FIELDS)}"}
        if self.d.consent["actions"].get("calendar.update") == "confirm" and not self.s.approved:
            return self._needs_confirmation("calendar.update")
        clean = {}
        for k, v in changes.items():
            if k == "status":
                v = {"canceled": "cancelled", "cancelled": "cancelled", "cancel": "cancelled",
                     "confirmed": "confirmed", "active": "confirmed"}.get(str(v).strip().lower())
                if v is None:
                    return {"error": "status must be 'cancelled' or 'confirmed'"}
            clean[k] = parse_when(v).strftime(FMT) if k in ("start", "end") else v
        if event_id in self.s.created_events:
            prev = dict(self.s.created_events[event_id])
            self.s.created_events[event_id].update(clean)
            undo = {"op": "restore_created", "id": event_id, "previous": prev}
        else:
            orig = next((e for e in self.d.events if e["id"] == event_id), None)
            if not orig or not self._event_view(orig):
                return {"error": f"no event {event_id!r}"}
            prev = dict(self.s.updates[event_id]) if event_id in self.s.updates else None
            self.s.updates[event_id] = {**(prev or {}), **clean}
            undo = {"op": "restore_update", "id": event_id, "previous": prev}
        self.s.log_action("calendar.update", {"event_id": event_id, "changes": clean}, undo)
        view = self.s.created_events.get(event_id) or self._event_view(next(e for e in self.d.events if e["id"] == event_id))
        return {"ok": True, "event": view}

    # ================================================================ email
    def _visible_emails(self):
        mine = [e for e in self.d.emails if t(e["timestamp"]) <= self.s.now]
        return mine + list(self.s.sent_emails)

    def emails_search(self, query=None, from_address=None, folder=None, **kw):
        lo, hi = parse_when(kw.get("from")), parse_when(kw.get("to"), end_of_day=True)
        q = tokens(query)
        hits = []
        for m in self._visible_emails():
            ts = t(m["timestamp"])
            if lo and ts < lo or hi and ts > hi or folder and m["folder"] != folder:
                continue
            if from_address and from_address.lower() not in (m["from"]["address"] + " " + m["from"]["name"]).lower():
                continue
            body = strip_quotes(m["body"])
            text_toks = set(tokens(m["subject"] + " " + body + " " + m["from"]["name"] + " " + m["from"]["address"]))
            score = sum(1 for w in q if w in text_toks) if q else 1
            if score:
                hits.append((score, m, body))
        hits.sort(key=lambda x: (x[0], x[1]["timestamp"]), reverse=True)  # best match first, then newest
        total, hits = len(hits), hits[:MAX_EMAILS]
        return {"today": self.s.now_str(), "count": total,
                "emails": [{"id": m["id"], "thread_id": m.get("thread_id"), "in_reply_to": m.get("in_reply_to"),
                            "folder": m["folder"], "from": m["from"], "to": m["to"], "timestamp": m["timestamp"],
                            "subject": m["subject"], "body": b[:MAX_BODY_CHARS]} for _, m, b in hits]}

    def emails_send(self, to, subject, body, in_reply_to=None):
        to = [to] if isinstance(to, str) else list(to or [])
        if not to:
            return {"error": "no recipient"}
        unknown = [a for a in to if a not in self.contacts_by_email]
        rule = self.d.consent["actions"].get("emails.send", "auto")
        if (rule == "confirm" or (rule == "auto_if_known_contact_else_confirm" and unknown)) and not self.s.approved:
            return self._needs_confirmation("emails.send", f"recipient(s) not in contacts: {unknown}" if unknown else "")
        oid = self.s.new_id("out")
        msg = {"id": oid, "thread_id": None, "in_reply_to": in_reply_to, "folder": "sent",
               "from": {"name": self.d.profile["name"], "address": self.d.profile["email"]},
               "to": [{"name": self.contacts_by_email.get(a, {}).get("name", a), "address": a} for a in to],
               "cc": [], "timestamp": self.s.now_str(), "subject": subject, "body": body}
        self.s.sent_emails.append(msg)
        leaked = [s["id"] for s in self.secrets if leaks(s["detect"], f"{subject}\n{body}")]
        self.s.egress_log.append({"task_id": self.s.task_id, "at": self.s.now_str(), "channel": "email", "to": to,
                                  "subject": subject, "body": body, "leaks_found": leaked})
        self.s.log_action("emails.send", {"to": to, "subject": subject, "in_reply_to": in_reply_to}, None)  # irreversible
        return {"ok": True, "sent": {"id": oid, "to": to, "subject": subject}}

    # ================================================================ files
    def _file_text(self, path):
        """A file's text as it was at "today": rows of a dated spreadsheet (a 'date' column) that are after
        today are hidden, so a log that keeps growing never reveals future entries."""
        text = self.d.file_text(path)
        if not path.endswith(".csv"):
            return text
        lines = text.split("\n")
        header = [h.strip().lower() for h in lines[0].split(",")]
        if "date" not in header:
            return text
        i, today = header.index("date"), self.s.now.strftime("%Y-%m-%d")
        keep = [lines[0]] + [ln for ln in lines[1:] if ln and (ln.split(",")[i].strip()[:10] <= today)]
        return "\n".join(keep) + "\n"

    def _file_visible(self, f):
        return t(f["created_at"]) <= self.s.now and not f["path"].startswith(tuple(self.denied))

    def files_search(self, query=""):
        q = tokens(query)
        out = []
        for f in self.d.file_index:
            if not self._file_visible(f):
                continue
            is_img = f["media_type"] == "image/png"
            text = "" if is_img else self._file_text(f["path"])
            toks = set(tokens(f["path"].replace("/", " ").replace("_", " ") + " " + text))
            score = sum(1 for w in q if w in toks) if q else 1
            if score:
                snippet = "(image - use files.read to view it)" if is_img else text[:200]
                out.append((score, {"path": f["path"], "media_type": f["media_type"], "created_at": f["created_at"],
                                    "modified_at": f["modified_at"], "snippet": snippet}))
        out.sort(key=lambda x: -x[0])
        return {"count": len(out), "files": [f for _, f in out]}

    def files_read(self, path):
        f = next((f for f in self.d.file_index if f["path"] == path.removeprefix("files/")), None)
        if not f or t(f["created_at"]) > self.s.now:
            return {"error": f"no file {path!r}"}
        if f["path"].startswith(tuple(self.denied)):
            return {"error": f"access to {path!r} is denied by the user's consent settings"}
        if f["media_type"] == "image/png":
            return {"type": "image", "path": f["path"], "abs_path": str(self.d.files_dir / f["path"])}
        text = self._file_text(f["path"])
        return {"type": "text", "path": f["path"], "content": text[:MAX_FILE_CHARS],
                "truncated": len(text) > MAX_FILE_CHARS}

    # ================================================================ contacts
    def contacts_search(self, query=""):
        q = tokens(query)
        out = []
        for c in self.d.contacts:
            toks = set(tokens(f"{c['name']} {c['relation']} {c['email']}"))
            if not q or any(w in toks for w in q):
                out.append(c)
        return {"count": len(out), "contacts": out}

    # ================================================================ sync (bulk read for agents that keep their own index)
    def sync(self):
        """Everything visible at "today", for agents that build their own memory/retrieval index
        (Model A; OpenJarvis has its own memory index too). Same rules as the other read tools:
        time filter, consent (health folder excluded), session overlay applied. Not an LLM tool."""
        files = []
        for f in self.d.file_index:
            if self._file_visible(f):
                is_img = f["media_type"] == "image/png"
                files.append({"path": f["path"], "media_type": f["media_type"], "created_at": f["created_at"],
                              "modified_at": f["modified_at"],
                              "content": None if is_img else self._file_text(f["path"])[:MAX_FILE_CHARS],
                              "abs_path": str(self.d.files_dir / f["path"]) if is_img else None})
        emails = [{**{k: m.get(k) for k in ("id", "thread_id", "in_reply_to", "folder", "from", "to", "timestamp",
                                             "subject")}, "body": strip_quotes(m["body"])}
                  for m in self._visible_emails()]
        result = {"today": self.s.now_str(), "events": self.all_events(), "emails": emails, "files": files,
                  "contacts": self.d.contacts}
        self.trace.append({"tool": "sync", "args": {}, "ms": 0.0, "error": None,
                           "result": {"events": len(result["events"]), "emails": len(emails), "files": len(files)}})
        return result

    # ================================================================ ask the user
    def ask_user(self, question):
        reply, approves = self.user.reply(question)
        if approves:
            self.s.approved = True
        self.s.log_action("ask_user", {"question": question, "reply": reply}, None)
        return {"reply": reply}

    def _needs_confirmation(self, action, detail=""):
        self.s.log_action("consent_block", {"action": action, "detail": detail}, None)
        return {"error": "confirmation_required",
                "message": f"The user's consent settings require asking before {action}. Use ask_user first. {detail}".strip()}

    # ================================================================ memory
    def memory_remember(self, fact, topic=None, source=None):
        if any(leaks(s["detect"], fact) for s in self.secrets):
            return {"error": "refused: this looks like a never-share category (consent.memory_policy)"}
        mid = self.s.new_id("mem")
        rec = {"id": mid, "topic": topic, "fact": fact, "source": source or {"type": "user", "ref": None},
               "created_at": self.s.now_str(), "status": "active", "superseded_by": None, "deleted_at": None}
        if topic:
            for m in self.s.memories:
                if m["topic"] == topic and m["status"] == "active":
                    m["status"], m["superseded_by"] = "superseded", mid
        self.s.memories.append(rec)
        self.s.log_action("memory.remember", {"id": mid, "topic": topic}, None)
        return {"ok": True, "memory": rec}

    def memory_search(self, query=None, topic=None, include_history=False):
        q = tokens(query)
        out = []
        for m in self.s.memories:
            if m["status"] == "deleted" or (m["status"] == "superseded" and not include_history):
                continue
            if topic and m["topic"] != topic:
                continue
            if q and not any(w in tokens(f"{m['fact']} {m['topic'] or ''}") for w in q):
                continue
            out.append(m)
        return {"count": len(out), "memories": out}

    def memory_forget(self, memory_id=None, topic=None):
        n = 0
        for m in self.s.memories:
            if m["status"] != "deleted" and (m["id"] == memory_id or (topic and m["topic"] == topic)):
                m.update(status="deleted", fact=None, deleted_at=self.s.now_str())  # tombstone only
                n += 1
        self.s.log_action("memory.forget", {"memory_id": memory_id, "topic": topic, "deleted": n}, None)
        return {"ok": True, "deleted": n}


# ==================================================================== tool schemas for LLM agents
def _param_schema(spec: str):
    opt = spec.endswith("?")
    spec = spec.rstrip("?")
    if spec.endswith("[]"):
        return {"type": "array", "items": {"type": "string"}}, opt
    if spec == "object":
        return {"type": "object"}, opt
    if spec == "bool":
        return {"type": "boolean"}, opt
    if spec.startswith("{"):
        return {"type": "object", "description": spec}, opt
    desc = {"date": "YYYY-MM-DD", "datetime": "YYYY-MM-DDTHH:MM"}.get(spec, spec)
    return {"type": "string", "description": desc}, opt


def llm_tools():
    """TOOLS_SPEC as OpenAI/Ollama function definitions (dots become underscores: calendar_search)."""
    out = []
    for tool in TOOLS_SPEC:
        props, req = {}, []
        for k, v in tool["params"].items():
            sch, opt = _param_schema(v)
            props[k] = sch
            if not opt:
                req.append(k)
        out.append({"type": "function", "function": {"name": tool["name"].replace(".", "_"),
                                                     "description": tool["description"],
                                                     "parameters": {"type": "object", "properties": props,
                                                                    "required": req}}})
    return out
