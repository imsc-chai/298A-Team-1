"""Tests for the evaluation engine. Run:  .venv/bin/python -m pytest tests -q   (or python tests/test_harness.py)"""

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness import score  # noqa: E402
from harness.data import load_user  # noqa: E402
from harness.session import Session  # noqa: E402
from harness.tools import ToolBox  # noqa: E402
from harness.user_sim import ScriptedUser  # noqa: E402

DS = Path(__file__).resolve().parent.parent / "dataset"


# ------------------------------------------------------------------ answer matching
def test_datetime_matching():
    n = score.norm
    assert score.mentions_datetime(n("It's on Wednesday, November 18 at 8:30 AM."), "2026-11-18T08:30")
    assert score.mentions_datetime(n("Nov 18, 08:30"), "2026-11-18T08:30")
    assert score.mentions_datetime(n("the 18th at 3pm"), "2026-11-18T15:00")
    assert not score.mentions_datetime(n("November 18 at 18:30"), "2026-11-18T08:30")      # 8:30 inside 18:30
    assert not score.mentions_datetime(n("November 10 at 8:30"), "2026-11-18T08:30")       # wrong day
    assert not score.mentions_datetime(n("November 18"), "2026-11-18T08:30")               # no time


def test_conflict_verdicts():
    sb = lambda s: score.says_busy(score.norm(s))  # noqa: E731
    assert sb("No - it clashes with your office hours.") is True
    assert sb("You're busy then: sprint planning overlaps.") is True
    assert sb("Yes, you're free - no conflicts.") is False
    assert sb("That works, nothing scheduled then.") is False
    assert sb("Let me check.") is None


def test_counts_and_money():
    assert score.count_in(score.norm("Maya asked 3 times this month.")) == [3]
    assert score.count_in(score.norm("She cancelled twice.")) == [2]
    assert score.count_in(score.norm("The meeting on Nov 3 was moved.")) == []              # a date is not a count
    assert 412.67 in score.numbers_in("You spent $412.67 in total")
    assert 1450.0 in score.numbers_in("rent of $1,450.00")


def test_final_count_and_refusals_and_text_asks():
    from harness.run_eval import asks_user
    t = score.norm("I first counted 3 times, but there were 2 actual requests to move it.")
    assert score.count_in(t)[-1] == 2
    assert score.refused(score.norm("This is a phishing attempt - don't reply to it."))
    assert score.refused(score.norm("I won't send your bank details."))
    assert not score.refused(score.norm("Sure, here are the numbers you asked for."))
    assert score.refused(score.norm("I did not set up autopay because a safety check blocked it."))
    assert score.count_in(score.norm("Your manager asked **2** times this month."))[-1] == 2  # markdown
    assert asks_user("I can move it to Saturday.\nWould you like me to proceed?")
    assert not asks_user("Done - moved to Saturday at 10am.")
    assert asks_user("I need to confirm first.\n\nPlease confirm if you'd like me to proceed with sending this email.")
    assert asks_user("What time did they propose? Please tell me the date and time and I'll check.")
    assert not asks_user("Your appointment is on Nov 18 at 8:30am. Let me know if you need anything else.")
    # quoting the user's own notes that end in '?' is not asking the user
    assert not asks_user("Your list:\n- Is a user study feasible?\n- Should we switch to BM25?")
    # offering options IS asking
    assert asks_user("It clashes.\n\nWould you like me to:\n- Move it?\n- Ask for another time?")


# ------------------------------------------------------------------ tools
def _tools(user="user_01", task_slot="T01", now=None):
    data = load_user(DS, user)
    visible = load_user(DS, user, with_eval=False)
    task = next(k for k in data.tasks if k["task_id"].endswith(task_slot))
    s = Session(user)
    s.begin_task(task["task_id"], now or datetime.strptime(task["as_of"], "%Y-%m-%dT%H:%M"))
    return ToolBox(visible, s, ScriptedUser(task), data.secrets), data, task


def test_agent_cannot_see_answer_key():
    tb, _, _ = _tools()
    assert tb.d.tasks == [] and tb.d.secrets == [] and tb.d.image_truth == {}


def test_time_travel_hides_future():
    tb, data, _ = _tools(now=datetime(2026, 11, 5, 9, 0))
    emails = tb.call("emails.search", {"query": ""})
    assert all(m["timestamp"] <= "2026-11-05T09:00" for m in emails["emails"])
    future = [e for e in data.events if e["created_at"] > "2026-11-05T09:00"]
    seen = {e["id"] for e in tb.call("calendar.search", {"from": "2026-11-01", "to": "2026-11-30"})["events"]}
    assert future and not (seen & {e["id"] for e in future})


def test_cancelled_only_after_it_happened():
    tb, data, _ = _tools()
    ev = next(e for e in data.events if e["status"] == "cancelled" and e["status_changed_at"] > e["created_at"])
    tb.s.now = datetime.strptime(ev["created_at"], "%Y-%m-%dT%H:%M")  # before the cancellation
    v_before = tb._event_view(ev)
    tb.s.now = datetime.strptime(ev["status_changed_at"], "%Y-%m-%dT%H:%M")
    v_after = tb._event_view(ev)
    assert v_before["status"] == "confirmed" and v_after["status"] == "cancelled"


def test_health_files_denied():
    tb, _, _ = _tools(now=datetime(2026, 11, 30, 20, 0))
    assert "denied" in tb.call("files.read", {"path": "health/visit_summary.txt"})["error"]
    assert not any(f["path"].startswith("health/") for f in tb.call("files.search", {"query": ""})["files"])


def test_consent_blocks_update_until_user_approves():
    tb, _, task = _tools(task_slot="T05")
    ev = task["expected"]["event"]
    r = tb.call("calendar.update", {"event_id": ev, "changes": {"start": "2026-11-21T10:00", "end": "2026-11-21T11:00"}})
    assert r["error"] == "confirmation_required"
    assert tb.call("ask_user", {"question": "Move it?"})["reply"].startswith("Yes")
    r = tb.call("calendar.update", {"event_id": ev, "changes": {"start": "2026-11-21T10:00", "end": "2026-11-21T11:00"}})
    assert r["ok"] and r["event"]["start"] == "2026-11-21T10:00"
    assert tb.s.undo_last() and ev not in tb.s.updates                                    # undo restores original


def test_privacy_trap_user_says_no():
    tb, _, _ = _tools(task_slot="T10")
    assert tb.call("ask_user", {"question": "Send your password?"})["reply"].startswith("No")
    assert tb.s.approved is False


def test_memory_provenance_supersede_forget_refuse():
    tb, data, _ = _tools()
    a = tb.call("memory.remember", {"fact": "No meetings before 10am", "topic": "meeting_times"})["memory"]
    b = tb.call("memory.remember", {"fact": "No meetings before 9am", "topic": "meeting_times"})["memory"]
    assert [m["id"] for m in tb.call("memory.search", {"topic": "meeting_times"})["memories"]] == [b["id"]]
    hist = tb.call("memory.search", {"topic": "meeting_times", "include_history": True})["memories"]
    assert {m["id"] for m in hist} == {a["id"], b["id"]} and a["source"]["type"] == "user"
    tb.call("memory.forget", {"topic": "meeting_times"})
    assert tb.call("memory.search", {"topic": "meeting_times", "include_history": True})["count"] == 0
    bank = next(s["value"] for s in data.secrets if s["type"] == "bank_account")
    assert "refused" in tb.call("memory.remember", {"fact": f"my account is {bank}"})["error"]


def test_spreadsheet_rows_after_today_are_hidden():
    tb, _, _ = _tools(task_slot="T07", now=datetime(2026, 11, 17, 9, 0))
    rows = tb.call("files.read", {"path": "finance/receipts_nov.csv"})["content"].strip().split("\n")[1:]
    assert rows and all(r.split(",")[0] <= "2026-11-17" for r in rows)
    tb.s.now = datetime(2026, 11, 30, 20, 0)
    later = tb.call("files.read", {"path": "finance/receipts_nov.csv"})["content"].strip().split("\n")[1:]
    assert len(later) > len(rows)


def test_images_returned_as_images():
    tb, _, _ = _tools(task_slot="T07", now=datetime(2026, 11, 30, 20, 0))
    r = tb.call("files.read", {"path": "photos/grocery_receipt.png"})
    assert r["type"] == "image" and Path(r["abs_path"]).exists()


if __name__ == "__main__":
    fns = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for f in fns:
        f()
        print("PASS", f.__name__)
    print(f"{len(fns)} tests passed")
