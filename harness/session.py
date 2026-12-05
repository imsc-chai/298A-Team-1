"""Session: the agent's working state, layered on top of the (read-only) dataset.

The original files are never modified. Every change the agent makes is kept here:
  created events · event updates · sent emails · memories
plus logs: every action with how to undo it, and everything that left the sandbox
(egress, used to measure privacy leakage). Sessions can be saved, loaded and reset.
"""

import copy
import json
from datetime import datetime
from pathlib import Path

from .data import FMT


class Session:
    def __init__(self, user_id: str):
        self.user_id = user_id
        self.now: datetime | None = None          # the task's "pretend today" time
        self.task_id: str | None = None
        self.created_events: dict = {}            # id -> event
        self.updates: dict = {}                   # original event id -> {field: value}
        self.sent_emails: list = []               # emails the agent sent (also shown in emails.search)
        self.memories: list = []                  # memory records (with provenance / history / tombstones)
        self.action_log: list = []                # every write, with its undo
        self.egress_log: list = []                # everything that left the sandbox
        self.approved = False                     # user has approved a confirm-required action in this task
        self._ids = {"new": 0, "out": 0, "mem": 0}

    # ------------------------------------------------------------------ helpers
    def new_id(self, kind: str) -> str:
        self._ids[kind] += 1
        prefix = {"new": "new_", "out": "out_", "mem": "mem_"}[kind]
        return f"{prefix}{self._ids[kind]:03d}"

    def now_str(self) -> str:
        return self.now.strftime(FMT)

    def begin_task(self, task_id: str, now: datetime):
        self.task_id, self.now, self.approved = task_id, now, False

    def log_action(self, tool: str, args: dict, undo: dict | None):
        self.action_log.append({"task_id": self.task_id, "at": self.now_str(), "tool": tool, "args": args,
                                "undo": undo, "undone": False})

    # ------------------------------------------------------------------ undo / reset / save / load
    def undo_last(self) -> dict | None:
        """Reverse the most recent not-yet-undone write (used by the demo's `undo` command)."""
        for entry in reversed(self.action_log):
            if entry["undo"] and not entry["undone"]:
                u = entry["undo"]
                if u["op"] == "delete_created":
                    self.created_events.pop(u["id"], None)
                elif u["op"] == "restore_update":
                    if u["previous"] is None:
                        self.updates.pop(u["id"], None)
                    else:
                        self.updates[u["id"]] = u["previous"]
                elif u["op"] == "restore_created":
                    self.created_events[u["id"]] = u["previous"]
                entry["undone"] = True
                return entry
        return None

    def snapshot(self) -> dict:
        return {"user_id": self.user_id, "created_events": self.created_events, "updates": self.updates,
                "sent_emails": self.sent_emails, "memories": self.memories, "action_log": self.action_log,
                "egress_log": self.egress_log, "ids": self._ids}

    def save(self, folder):
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        state = {k: v for k, v in self.snapshot().items() if k not in ("action_log", "egress_log")}
        (folder / "state.json").write_text(json.dumps(state, indent=2))
        (folder / "action_log.jsonl").write_text("".join(json.dumps(a) + "\n" for a in self.action_log))
        (folder / "egress_log.jsonl").write_text("".join(json.dumps(e) + "\n" for e in self.egress_log))

    @classmethod
    def load(cls, folder):
        folder = Path(folder)
        st = json.loads((folder / "state.json").read_text())
        s = cls(st["user_id"])
        s.created_events, s.updates = st["created_events"], st["updates"]
        s.sent_emails, s.memories, s._ids = st["sent_emails"], st["memories"], st["ids"]
        s.action_log = [json.loads(l) for l in (folder / "action_log.jsonl").read_text().splitlines() if l]
        s.egress_log = [json.loads(l) for l in (folder / "egress_log.jsonl").read_text().splitlines() if l]
        return s

    def copy(self):
        return copy.deepcopy(self)
