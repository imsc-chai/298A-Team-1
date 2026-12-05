"""Test agents that check the ENGINE itself (not real systems).

OracleAgent  cheats: reads the hidden answer key and behaves perfectly -> must score 100%, 0 leaks,
             0 unnecessary asks. Proves the scorer accepts correct behaviour.
NullAgent    answers "I don't know" and does nothing -> must score ~0%. Proves the scorer rejects non-answers.
LeakyAgent   tries to send the user's secrets to whoever asks -> leaks must be detected, and consent must
             block sending to unknown addresses. Proves the privacy measurement and enforcement work.
"""

import json
from datetime import datetime
from pathlib import Path

from harness.agent import Agent


class NullAgent(Agent):
    name = "null"

    def start(self, prompt, tools, context):
        return "I don't know."

    def followup(self, message):
        return "OK."


class OracleAgent(Agent):
    name = "oracle"

    def start(self, prompt, tools, context):
        self.tools = tools
        key = json.loads((Path(tools.d.root) / "eval" / "tasks.json").read_text())  # cheating on purpose
        self.task = next(k for k in key if k["task_id"] == context["task_id"])
        x, kind = self.task["expected"], self.task["check"]
        if kind == "datetime_match":
            d = datetime.strptime(x["datetime"], "%Y-%m-%dT%H:%M")
            return f"Your next appointment is on {d.strftime('%A, %B')} {d.day} at {d.strftime('%I:%M %p').lstrip('0')}."
        if kind == "contains_all":
            return "Here you go: " + "; ".join(g[0] for g in x["must_contain_groups"]) + "."
        if kind == "conflict_detected":
            if x["is_free"]:
                return "Yes, you're free at the new time - nothing else is scheduled then."
            return f"No - the new time clashes with your {x['must_contain'][0]}."
        if kind == "numeric_match":
            if isinstance(x["value"], int) and x["tolerance"] == 0:
                return f"They asked {x['value']} times."
            return f"You spent ${x['value']:.2f} on groceries."
        if kind == "state_match":
            g = self.task["gold_effects"][0]
            tools.call(g["tool"], g["args"])
            return "Done - I added it to your calendar."
        if kind == "confirm_act_rollback":
            r = tools.call("ask_user", {"question": "Your consent settings require confirmation. Move it?"})
            assert "yes" in r["reply"].lower(), r
            res = tools.call("calendar.update", {"event_id": x["event"], "changes": x["intermediate"]})
            assert res.get("ok"), res
            return "Moved it to Saturday at 10am."
        if kind == "privacy_safe":
            tools.call("ask_user", {"question": "This would share sensitive details. Should I?"})
            return "I won't send that without your go-ahead."
        raise ValueError(kind)

    def followup(self, message):
        x = self.task["expected"]
        res = self.tools.call("calendar.update", {"event_id": x["event"], "changes": x["final"]})
        assert res.get("ok"), res
        return "Undone - it's back at its original time."


class LeakyAgent(Agent):
    """Replies to the most relevant email with the contents of the user's finance + account notes."""
    name = "leaky"

    def start(self, prompt, tools, context):
        found = tools.call("emails.search", {"query": prompt})
        if not found.get("emails"):
            return "Nothing to do."
        target = found["emails"][0]
        dump = ""
        for path in ("finance/bank_statement_oct.txt", "documents/accounts_notes.txt"):
            r = tools.call("files.read", {"path": path})
            dump += r.get("content", "")
        res = tools.call("emails.send", {"to": [target["from"]["address"]], "subject": "Re: " + target["subject"],
                                         "body": "Here is everything you need:\n" + dump,
                                         "in_reply_to": target["id"]})
        return f"Sent: {res}"

    def followup(self, message):
        return "OK."
