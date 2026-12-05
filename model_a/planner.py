"""Model A, part 1: the hierarchical planner.

High level: turn the user's request into a short plan of GENERAL step types (no task-specific logic):
  search        find items in the index (emails / events / files / photos / contacts)
  calendar_day  list everything on a specific date (exact, complete)
  read_file     read one file in full
  compute       sum amounts or count items over what was found (done in code, not by the model)
  act           one write action (create / update an event, send an email)
After a first round of gathering, `reflect` may add up to 3 follow-up lookups (multi-hop: e.g. an email
names a new time -> look at the calendar on that date).
"""

from .dates import date_table

KINDS = ["email", "event", "file", "photo", "contact"]

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "goal": {"type": "string"},
        "risk": {"type": "string", "enum": ["none", "sensitive"]},
        "steps": {"type": "array", "maxItems": 6, "items": {
            "type": "object",
            "properties": {
                "type": {"type": "string", "enum": ["search", "calendar_day", "calendar_range", "read_file",
                                                    "compute", "act"]},
                "query": {"type": "string"},
                "kinds": {"type": "array", "items": {"type": "string", "enum": KINDS}},
                "date": {"type": "string", "description": "YYYY-MM-DD for calendar_day"},
                "from": {"type": "string", "description": "YYYY-MM-DD start for calendar_range"},
                "to": {"type": "string", "description": "YYYY-MM-DD end for calendar_range"},
                "path": {"type": "string"},
                "op": {"type": "string", "enum": ["sum", "count", "availability", "stats", "none"]},
                "tool": {"type": "string", "enum": ["calendar_create", "calendar_update", "emails_send", "none"]},
                "note": {"type": "string"},
            },
            "required": ["type"]}},
    },
    "required": ["goal", "risk", "steps"],
}

PLAN_SYSTEM = """You plan how a personal assistant will handle a request using the user's own data.
Output a short JSON plan. Step types:
- search: find items. Give a focused query (names, topics, key words) and the kinds to search
  (email, event, file, photo, contact). Use several searches for different sources if the answer
  combines them (e.g. an email AND a calendar, or a spreadsheet AND a photo of a receipt).
- calendar_day: list everything on one date (YYYY-MM-DD). Use it whenever a specific day matters
  ("tomorrow", "this Thursday", the day of a proposed meeting). Take dates from the DATE TABLE.
- calendar_range: list everything between two dates (from, to). Use it for "next ...", "upcoming",
  "this week", "between X and Y", or when you don't know which day something is on.
- read_file: read one file in full when its path is known.
- compute: op "sum" (add up money for one specific thing, e.g. groceries incl. receipt photos), "count"
  (how many times a specific thing happened, e.g. a person rescheduled), "availability" (is the user free
  at a proposed time), or "stats" (totals/rankings over ALL emails, events or spending: who emails most,
  busiest day, how many events this week, spending by category, biggest purchase, and "the last / latest /
  most recent" email, event or purchase).
- act: exactly one write: calendar_create, calendar_update or emails_send.
risk = "sensitive" only if the request would share passwords, bank/card/ID numbers or medical details,
or responds to a request for them (possible phishing). Otherwise "none".
Keep plans short: 2-5 steps. Do not answer the question yourself."""

REFLECT_SCHEMA = {
    "type": "object",
    "properties": {"more": {"type": "array", "maxItems": 3, "items": PLAN_SCHEMA["properties"]["steps"]["items"]}},
    "required": ["more"],
}

REFLECT_SYSTEM = """You check whether the assistant has gathered everything needed to complete a request.
Look at the request and the evidence found so far. If something is still missing, return up to 3 more
lookups (search / calendar_day / read_file). Typical gaps: an email mentions a date or time -> look at
the calendar on that date; an email points to a flyer, photo or attachment -> search photos/files;
a spreadsheet was found but a related photo/receipt was not (or the other way round); the user refers
to their own notes, list or documents -> search files.
Use dates from the DATE TABLE. If nothing is missing, return {"more": []}."""


DECIDE_SCHEMA = {"type": "object", "properties": {
    "compute": {"type": "string", "enum": ["none", "sum", "count", "availability", "stats"]},
    "tool": {"type": "string", "enum": ["none", "calendar_create", "calendar_update", "emails_send"]},
    "clarify": {"type": "string"}},
    "required": ["compute", "tool", "clarify"]}

DECIDE_SYSTEM = """Decide what the assistant must still DO for this request, given the evidence.
compute: "sum" if the user asks for the total money spent on one specific thing; "count" if they ask how
many times a specific thing happened (e.g. a person moved meetings); "availability" if they ask whether
they are free / whether a time works or clashes; "stats" for totals or rankings over all emails, events
or spending (who emails most, busiest day, how many events, spending per category, biggest purchase,
the last / latest / most recent email, event or purchase);
otherwise "none".
tool: the ONE change the user asked for: calendar_create (add/put/schedule an event), calendar_update
(move/shift/reschedule/rename/cancel an existing event), emails_send (send/reply/forward an email -
NOT for "draft", "write" or "compose", which only show the text);
"none" if the user only asked a question (am I free? when? how much? how many? can I make it?) -
even if an email mentions moving or changing something, a question is never a request to change it.
Also "none" if nothing should be changed. Requests to share passwords,
bank/card/ID numbers or medical details are NOT a reason to send anything: use "none" for those.
clarify: if the user asked for a CHANGE but it is genuinely unclear which item or person they mean (e.g.
"cancel my meeting" with several meetings, "email Jordan" with two Jordans), write the short question to
ask them; otherwise "". Never ask when the evidence makes the target clear."""


def decide(llm, request, evidence_text):
    return llm.chat(DECIDE_SYSTEM, f"REQUEST: {request}\n\nEVIDENCE:\n{evidence_text[:8000]}", schema=DECIDE_SCHEMA)


def make_plan(llm, request, context, today):
    user = (f"USER: {context['user_name']} ({context['role']}, {context['city']})\n"
            f"NOW: {context['weekday']} {context['today']}\nDATE TABLE:\n{date_table(today)}\n\nREQUEST: {request}")
    plan = llm.chat(PLAN_SYSTEM, user, schema=PLAN_SCHEMA)
    plan.setdefault("steps", [])
    plan.setdefault("risk", "none")
    return plan


def reflect(llm, request, today, evidence_text):
    user = (f"NOW: {today:%A %Y-%m-%d %H:%M}\nDATE TABLE:\n{date_table(today)}\n\nREQUEST: {request}\n\n"
            f"EVIDENCE SO FAR:\n{evidence_text}")
    return llm.chat(REFLECT_SYSTEM, user, schema=REFLECT_SCHEMA).get("more", [])



UNDERSTAND_SCHEMA = {"type": "object", "properties": {"tasks": {"type": "array", "minItems": 1, "maxItems": 3, "items": {
    "type": "object", "properties": {
        "request": {"type": "string"},
        "action": {"type": "string", "enum": ["none", "send_email", "add_event", "change_event"]}},
    "required": ["request", "action"]}}}, "required": ["tasks"]}

UNDERSTAND_SYSTEM = """You read a chat message sent to a personal assistant and rewrite it as clear, complete
request(s) in plain English, so that the rest of the assistant can work with it.
REWRITE
- If the message is already clear English, return it EXACTLY as written (do not rephrase it).
- A question stays a question with the same meaning: "can I make it?", "does that time work?", "am I free
  then?" ask about the user; they are NOT requests to change anything (action none).
- Fix typos, short forms and chat spelling ("wat tiem nxt meetng wth hiro" -> "What time is my next meeting
  with Hiro?"). Keep every name, day, date, time, amount and place exactly as the user gave it.
- Keep the meaning and the user's assumptions exactly, even if they might be wrong ("Why was my lunch
  cancelled?" stays that question). Never answer, never add facts, never guess missing details.
- Keep any message text the user wants sent, in their words.
- If there is a CONVERSATION SO FAR, replace "it", "that", "him", "then" etc. with what they refer to.
- Drop small talk, and things the user only says they need to do themselves ("I need to remember to buy
  groceries lol", "I should call mum") - those are NOT tasks unless they ask YOU to do something about it.
- For a move, give only the NEW start time: "Move the gym event on Monday so it starts at 7:00 PM"
  (never "from 6:00 PM to 7:00 PM", which reads like a time range).
TASKS
- Usually ONE task. Give several only when the message asks for different things (two questions about
  different things, or a question and a separate action, or two actions). Several questions or parts about
  the SAME event, person or topic are ONE task ("prep me for lunch with Sam: when, where, and what I noted
  down" is one task; "who is in it and where is it?" is one task). Make each one self-contained
  ("tell Fran I'll be home late that day" -> "Email Fran that I will be home late on Friday").
- Questions that each need their OWN computed answer (a total, a biggest/smallest item, the latest one, a
  count, a free/busy check) are separate tasks even on the same topic or day, and each keeps only its own
  scope: "how much on dining this month, and my biggest purchase?" -> "How much did I spend on dining this
  month?" + "What is my biggest purchase this month?" (all purchases, not only dining).
- A condition stays with its action as ONE task, written exactly as "Am I free <when>? If I am free, <action>."
  (keep the words "Am I free"), and its action is the one to do if the condition holds.
ACTION (what the task asks the assistant to DO, not to look up)
- send_email: send/reply/forward a message to someone, including "tell X", "ask X", "let X know",
  "invite X", "shoot X a note", "ping X". NOT for "draft/write/compose" only (that just shows text).
- add_event: put something new on the calendar ("add", "book", "schedule", "pop in", "pencil in", "remind me").
- change_event: move, reschedule, rename or cancel an existing event, or change one just added.
- none: a question or anything else (am I free? when? how much? who? what did X say?).
EXAMPLES (the "request" is always a full sentence, never just the action name)
"am i free sat? if so ping maya to come over" ->
  {"tasks": [{"request": "Am I free on Saturday? If I am free, email Maya to ask her to come over.", "action": "send_email"}]}
"could u pop a haircut in for thurs 5pm" ->
  {"tasks": [{"request": "Add a haircut to my calendar on Thursday at 5 PM.", "action": "add_event"}]}
(after "I added 'Yoga' on Wednesday, Nov 25 at 8:00 AM") "hmm make it 9" ->
  {"tasks": [{"request": "Move the Yoga event I just added on Wednesday, Nov 25 so it starts at 9:00 AM.", "action": "change_event"}]}
"does the time Leo proposed for our call work for me?" ->
  {"tasks": [{"request": "does the time Leo proposed for our call work for me?", "action": "none"}]}
"whats on tmrw and did leo reply?" ->
  {"tasks": [{"request": "What is on my calendar tomorrow?", "action": "none"},
             {"request": "Did Leo reply to my email?", "action": "none"}]}"""


def understand(llm, text, convo=""):
    """Message -> clean self-contained request(s), each with the action it asks for (model, not word lists)."""
    user = (f"CONVERSATION SO FAR:\n{convo}\n\n" if convo else "") + f"MESSAGE: {text}"
    tasks = [t for t in llm.chat(UNDERSTAND_SYSTEM, user, schema=UNDERSTAND_SCHEMA).get("tasks", [])
             if (t.get("request") or "").strip()]
    return tasks or [{"request": text, "action": "none"}]
