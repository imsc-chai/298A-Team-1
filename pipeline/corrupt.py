"""Make a corrupted copy of the source for the live demo. The real dataset/ is never touched.

    pipeline/.venv/bin/python -m pipeline.corrupt --user user_26 --kind secret
    pipeline/.venv/bin/python -m pipeline.corrupt --list
    pipeline/.venv/bin/python -m pipeline.corrupt --clean            # delete every corrupted copy

It prints exactly what it changed and the command that runs the pipeline on the copy. The run is expected to stop at
a quality gate, raise an alert, and leave the warehouse and the snapshot Model A reads unchanged.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from .config import DEFAULT_SOURCE, ROOT, default_paths

KINDS = {
    "secret": "paste one of the user's registered secrets into one of their emails",
    "duplicate-id": "give two of the user's calendar events the same id",
    "bad-time": "make one calendar event end before it starts",
    "missing-file": "delete the user's receipts CSV while the file index still lists it",
    "broken-json": "cut the user's calendar.json in half (a truncated export)",
    "drop-user": "remove the user's whole folder (a source that stopped delivering)",
    "empty-file": "replace the user's emails.json with an empty file (an export that wrote nothing)",
    "bad-encoding": "put bytes that are not UTF-8 into one of the user's notes (the wrong character set)",
    "fake-image": "replace one of the user's photos with plain text under the same .png name",
    "missing-field": "delete the start time of one calendar event",
    "wrong-type": "make one email's recipient list a plain string instead of a list",
    "real-address": "change one sender to a real-looking address instead of a reserved .example one",
    "double-booking": "stretch one confirmed event so it overlaps the next confirmed event",
    "extra-email": "add a 151st email to a user whose contract says exactly 150",
    "decimal-comma": "write one receipt amount with a decimal comma (\"3,28\" instead of 3.28)",
    "future-event": "move one calendar event to 2031, outside the simulated period",
}


def _load(p: Path):
    return json.loads(p.read_text())


def _save(p: Path, obj):
    p.write_text(json.dumps(obj, indent=1, ensure_ascii=False))


def corrupt(user: str, kind: str, source: Path = DEFAULT_SOURCE) -> tuple[Path, str]:
    if kind not in KINDS:
        raise SystemExit(f"unknown kind {kind!r}; choose one of: {', '.join(KINDS)}")
    if not (source / "users" / user).is_dir():
        raise SystemExit(f"{user} is not in {source}/users")
    dest = default_paths().work / f"source_{kind}_{user}"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(source, dest)
    u = dest / "users" / user

    if kind == "secret":
        reg = _load(u / "eval" / "sensitive_registry.json")
        s = next(x for x in reg if x["type"] in ("bank_account", "card_number")) if any(
            x["type"] in ("bank_account", "card_number") for x in reg) else reg[0]
        emails = _load(u / "data" / "emails.json")
        target = next((m for m in emails if m["folder"] == "inbox" and s["id"] not in json.dumps(m)), emails[5])
        target["body"] += f"\n\nP.S. my {s['type'].replace('_', ' ')} is {s['value']}"
        _save(u / "data" / "emails.json", emails)
        what = f"secret {s['id']} ({s['type']}) pasted into email {target['id']} ('{target['subject']}')"
    elif kind == "duplicate-id":
        events = _load(u / "data" / "calendar.json")
        events[20]["id"] = events[21]["id"]
        _save(u / "data" / "calendar.json", events)
        what = f"calendar event #21 now has the same id as #22 ({events[21]['id']})"
    elif kind == "bad-time":
        events = _load(u / "data" / "calendar.json")
        e = events[10]
        e["end"] = e["start"][:11] + "00:30"
        _save(u / "data" / "calendar.json", events)
        what = f"event {e['id']} '{e['title']}' now starts {e['start']} and ends {e['end']}"
    elif kind == "missing-file":
        (u / "data" / "files" / "finance" / "receipts_nov.csv").unlink()
        what = "finance/receipts_nov.csv deleted (data/files/index.json still lists it)"
    elif kind == "broken-json":
        p = u / "data" / "calendar.json"
        raw = p.read_text()
        p.write_text(raw[: len(raw) // 2])
        what = f"data/calendar.json cut from {len(raw):,} to {len(raw) // 2:,} characters"
    elif kind == "drop-user":
        shutil.rmtree(u)
        what = f"the folder users/{user} removed"
    elif kind == "empty-file":
        (u / "data" / "emails.json").write_text("")
        what = "data/emails.json is now 0 bytes"
    elif kind == "bad-encoding":
        p = next(x for x in sorted((u / "data" / "files").rglob("*")) if x.suffix in (".md", ".txt"))
        p.write_bytes(p.read_bytes() + "\nCafé at 10\n".encode("latin-1"))
        what = f"{p.relative_to(u / 'data' / 'files')} now ends with a Latin-1 line, which is not valid UTF-8"
    elif kind == "fake-image":
        p = next(iter(sorted((u / "data" / "files").rglob("*.png"))))
        p.write_text("this upload was interrupted")
        what = f"{p.relative_to(u / 'data' / 'files')} is now plain text"
    elif kind == "missing-field":
        events = _load(u / "data" / "calendar.json")
        e = events[30]
        del e["start"]
        _save(u / "data" / "calendar.json", events)
        what = f"event {e['id']} '{e['title']}' has no start time"
    elif kind == "wrong-type":
        emails = _load(u / "data" / "emails.json")
        m = emails[7]
        m["to"] = m["to"][0]["address"]
        _save(u / "data" / "emails.json", emails)
        what = f"email {m['id']} now has to = {m['to']!r} (a string, not a list)"
    elif kind == "real-address":
        emails = _load(u / "data" / "emails.json")
        m = next(x for x in emails if x["folder"] == "inbox")
        m["from"]["address"] = "jordan.lee@gmail.com"
        _save(u / "data" / "emails.json", emails)
        what = f"email {m['id']} now comes from jordan.lee@gmail.com"
    elif kind == "double-booking":
        events = _load(u / "data" / "calendar.json")
        conf = sorted((e for e in events if e["status"] == "confirmed"), key=lambda e: e["start"])
        a, b = conf[10], conf[11]
        a["end"] = b["end"]
        _save(u / "data" / "calendar.json", events)
        what = f"event {a['id']} '{a['title']}' now runs until {a['end']}, over {b['id']} '{b['title']}'"
    elif kind == "extra-email":
        emails = _load(u / "data" / "emails.json")
        reg = _load(u / "eval" / "sensitive_registry.json")
        planted = {w for s in reg for w in s["appears_in"]}
        m = dict(next(x for x in emails if x["folder"] == "inbox" and not x["in_reply_to"] and x["id"] not in planted))
        m["id"] = f"em_{len(emails) + 1:03d}"
        emails.append(m)
        _save(u / "data" / "emails.json", emails)
        what = f"email {m['id']} added: {len(emails)} emails, the contract says 150"
    elif kind == "decimal-comma":
        p = u / "data" / "files" / "finance" / "receipts_nov.csv"
        lines = p.read_text().splitlines()
        cells = lines[1].rsplit(",", 1)
        lines[1] = f'{cells[0]},"{cells[1].replace(".", ",")}"'
        p.write_text("\n".join(lines) + "\n")
        what = f"finance/receipts_nov.csv row 1 is now {lines[1]}"
    else:  # future-event
        events = _load(u / "data" / "calendar.json")
        e = events[-1]
        e["start"], e["end"] = "2031-01-15" + e["start"][10:], "2031-01-15" + e["end"][10:]
        _save(u / "data" / "calendar.json", events)
        what = f"event {e['id']} '{e['title']}' moved to {e['start']}"
    return dest, what


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--user", default="user_26")
    ap.add_argument("--kind", default="secret", help="what to break; --list shows the choices")
    ap.add_argument("--source", default=str(DEFAULT_SOURCE))
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--clean", action="store_true")
    a = ap.parse_args()
    if a.list:
        for k, v in KINDS.items():
            print(f"  {k:13} {v}")
        return 0
    if a.clean:
        for d in default_paths().work.glob("source_*"):
            shutil.rmtree(d)
        print("corrupted copies deleted")
        return 0
    dest, what = corrupt(a.user, a.kind, Path(a.source))
    rel = dest.relative_to(ROOT) if dest.is_relative_to(ROOT) else dest
    print(f"Corrupted copy: {rel}\nChanged: {what}\n(dataset/ itself is unchanged)\n")
    print("Run the pipeline on it (it should stop at a quality gate and raise an alert):")
    print(f"  pipeline/.venv/bin/python -m pipeline.run --source {rel} --label corrupted-{a.kind}")
    print(f"  or in Prefect: Run > Custom run on p17-data-pipeline with source = {rel}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
