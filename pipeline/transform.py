"""Step 3, transform: turn one bronze snapshot into clean, typed tables (silver) and summaries (gold), saved as Parquet.

What happens to the raw data
  parse      JSON, CSV, text and PNG files become rows with fixed column types (timestamps, dates, decimals, lists)
  clean      email bodies split into new text / quoted reply / signature / newsletter footer; "Re:" stripped from
             subjects; addresses lower-cased; "City, ST" split; bill status "due 2026-12-05" split into status + date;
             rows missing a required field rejected; exact duplicates dropped (each counted, even when 0)
  privacy    registered secrets found in email text are masked as [REDACTED:Sxx] before anything is written;
             files the user's consent denies (health) are described by metadata only, never read
  enrich     user type and dev/val/test split on every row; local time converted to UTC with the user's time zone;
             weekday, hour, duration, lead time; sender and recipients matched to the user's contacts; photo size
  aggregate  gold tables: daily activity, spend by category, one row per user, per user type, and benchmark scores
             per evaluation run (recomputed from the run logs)
  convert    everything is written as Parquet; the big silver tables are partitioned by user type
"""

from __future__ import annotations

import csv
import json
import logging
import re
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb
from PIL import Image

from datagen.leaks import leaks

log = logging.getLogger("p17.pipeline")

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

# ------------------------------------------------------------------ table definitions (also the data dictionary)
SILVER = {
    "users": {"user_id": "VARCHAR", "name": "VARCHAR", "email": "VARCHAR", "role": "VARCHAR", "city": "VARCHAR",
              "state": "VARCHAR", "timezone": "VARCHAR", "archetype": "VARCHAR", "split": "VARCHAR",
              "consent_given_at": "TIMESTAMP", "read_denied": "VARCHAR[]", "cloud_egress": "VARCHAR"},
    "contacts": {"user_id": "VARCHAR", "contact_id": "VARCHAR", "name": "VARCHAR", "relation": "VARCHAR",
                 "email": "VARCHAR", "email_domain": "VARCHAR", "archetype": "VARCHAR"},
    "events": {"user_id": "VARCHAR", "event_id": "VARCHAR", "title": "VARCHAR", "start_local": "TIMESTAMP",
               "end_local": "TIMESTAMP", "start_utc": "TIMESTAMP", "end_utc": "TIMESTAMP", "timezone": "VARCHAR",
               "duration_min": "INTEGER", "weekday": "VARCHAR", "start_hour": "INTEGER", "location": "VARCHAR",
               "attendee_ids": "VARCHAR[]", "attendee_count": "INTEGER", "status": "VARCHAR",
               "is_cancelled": "BOOLEAN", "status_changed_at": "TIMESTAMP", "is_recurring": "BOOLEAN",
               "recurring_series": "VARCHAR", "notes": "VARCHAR", "created_at": "TIMESTAMP", "lead_time_h": "DOUBLE",
               "archetype": "VARCHAR", "split": "VARCHAR"},
    "emails": {"user_id": "VARCHAR", "email_id": "VARCHAR", "thread_id": "VARCHAR", "in_reply_to": "VARCHAR",
               "folder": "VARCHAR", "direction": "VARCHAR", "from_name": "VARCHAR", "from_address": "VARCHAR",
               "sender_contact_id": "VARCHAR", "sender_relation": "VARCHAR", "to_count": "INTEGER",
               "cc_count": "INTEGER", "sent_local": "TIMESTAMP", "sent_utc": "TIMESTAMP", "weekday": "VARCHAR",
               "hour": "INTEGER", "subject_raw": "VARCHAR", "subject": "VARCHAR", "is_reply": "BOOLEAN",
               "body_text": "VARCHAR", "quoted_text": "VARCHAR", "signature": "VARCHAR", "footer": "VARCHAR",
               "is_newsletter": "BOOLEAN", "words": "INTEGER", "raw_chars": "INTEGER", "clean_chars": "INTEGER",
               "secrets_redacted": "INTEGER", "archetype": "VARCHAR", "split": "VARCHAR"},
    "email_recipients": {"user_id": "VARCHAR", "email_id": "VARCHAR", "kind": "VARCHAR", "name": "VARCHAR",
                         "address": "VARCHAR", "contact_id": "VARCHAR", "relation": "VARCHAR",
                         "archetype": "VARCHAR"},
    "files": {"user_id": "VARCHAR", "path": "VARCHAR", "folder": "VARCHAR", "file_name": "VARCHAR",
              "media_type": "VARCHAR", "format": "VARCHAR", "size_bytes": "BIGINT", "created_at": "TIMESTAMP",
              "modified_at": "TIMESTAMP", "is_image": "BOOLEAN", "width": "INTEGER", "height": "INTEGER",
              "lines": "INTEGER", "words": "INTEGER", "consent": "VARCHAR", "archetype": "VARCHAR"},
    "receipts": {"user_id": "VARCHAR", "date": "DATE", "weekday": "VARCHAR", "merchant": "VARCHAR",
                 "category": "VARCHAR", "amount": "DECIMAL(10,2)", "archetype": "VARCHAR"},
    "bills": {"user_id": "VARCHAR", "date": "DATE", "payee": "VARCHAR", "item": "VARCHAR",
              "amount": "DECIMAL(10,2)", "status": "VARCHAR", "due_date": "DATE", "status_raw": "VARCHAR",
              "archetype": "VARCHAR"},
    "eval_runs": {"system": "VARCHAR", "model": "VARCHAR", "split": "VARCHAR", "run": "INTEGER", "mode": "VARCHAR",
                  "run_folder": "VARCHAR", "started": "TIMESTAMP", "finished": "TIMESTAMP", "tasks": "INTEGER",
                  "reported_success_pct": "DOUBLE", "reported_leak_pct": "DOUBLE",
                  "reported_p95_latency_s": "DOUBLE"},
    "task_results": {"system": "VARCHAR", "split": "VARCHAR", "run": "INTEGER", "run_folder": "VARCHAR",
                     "task_id": "VARCHAR", "user_id": "VARCHAR", "slot": "VARCHAR", "category": "VARCHAR",
                     "archetype": "VARCHAR", "success": "BOOLEAN", "asked": "BOOLEAN", "should_ask": "BOOLEAN",
                     "unnecessary_ask": "BOOLEAN", "missed_ask": "BOOLEAN", "leaked": "BOOLEAN",
                     "forbidden_leak": "BOOLEAN", "latency_s": "DOUBLE", "tool_calls": "INTEGER",
                     "llm_calls": "INTEGER", "tokens_in": "BIGINT", "tokens_out": "BIGINT", "error": "BOOLEAN"},
}
RESTRICTED = {
    "tasks": {"user_id": "VARCHAR", "task_id": "VARCHAR", "slot": "VARCHAR", "category": "VARCHAR",
              "as_of": "TIMESTAMP", "should_ask": "BOOLEAN", "depends_on": "VARCHAR[]", "hops": "INTEGER",
              "required_tools": "VARCHAR[]", "archetype": "VARCHAR", "split": "VARCHAR"},
}
KEYS = {"users": ("user_id",), "contacts": ("user_id", "contact_id"), "events": ("user_id", "event_id"),
        "emails": ("user_id", "email_id"), "files": ("user_id", "path"),
        "eval_runs": ("system", "split", "run"), "task_results": ("system", "split", "run", "task_id")}
REQUIRED = {"events": ("event_id", "start_local", "end_local"), "emails": ("email_id", "sent_local", "from_address"),
            "contacts": ("contact_id",), "receipts": ("date", "amount"), "bills": ("date", "amount")}
PARTITIONED = ("events", "emails", "email_recipients")   # partitioned by archetype in the lake

GOLD_SQL = {
    "daily_activity": """
        WITH days AS (SELECT u.user_id, u.archetype, u.split, CAST(d.range AS DATE) AS day
                      FROM users u, range(TIMESTAMP '2026-11-01', TIMESTAMP '2026-12-01', INTERVAL 1 DAY) d),
             ev AS (SELECT user_id, CAST(start_local AS DATE) AS day,
                           count(*) FILTER (WHERE NOT is_cancelled) AS events,
                           count(*) FILTER (WHERE is_cancelled) AS cancelled,
                           coalesce(sum(duration_min) FILTER (WHERE NOT is_cancelled), 0) AS busy_min
                    FROM events GROUP BY ALL),
             em AS (SELECT user_id, CAST(sent_local AS DATE) AS day,
                           count(*) FILTER (WHERE direction = 'received') AS emails_received,
                           count(*) FILTER (WHERE direction = 'sent') AS emails_sent
                    FROM emails GROUP BY ALL),
             sp AS (SELECT user_id, date AS day, sum(amount) AS spend FROM receipts GROUP BY ALL)
        SELECT days.*, coalesce(ev.events, 0) AS events, coalesce(ev.cancelled, 0) AS cancelled,
               coalesce(ev.busy_min, 0) AS busy_min, coalesce(em.emails_received, 0) AS emails_received,
               coalesce(em.emails_sent, 0) AS emails_sent, coalesce(sp.spend, 0) AS spend
        FROM days LEFT JOIN ev USING (user_id, day) LEFT JOIN em USING (user_id, day) LEFT JOIN sp USING (user_id, day)
        ORDER BY user_id, day""",
    "spend_by_category": """
        SELECT user_id, archetype, category, count(*) AS receipts, sum(amount) AS total, round(avg(amount), 2) AS average
        FROM receipts GROUP BY ALL ORDER BY user_id, total DESC""",
    "user_summary": """
        SELECT u.user_id, u.name, u.archetype, u.split, u.timezone,
               (SELECT count(*) FROM events e WHERE e.user_id = u.user_id) AS events,
               (SELECT count(*) FROM events e WHERE e.user_id = u.user_id AND e.is_cancelled) AS cancelled,
               (SELECT round(sum(duration_min) / 60.0, 1) FROM events e
                 WHERE e.user_id = u.user_id AND NOT e.is_cancelled) AS busy_hours,
               (SELECT count(*) FROM emails m WHERE m.user_id = u.user_id AND m.direction = 'received') AS emails_received,
               (SELECT count(*) FROM emails m WHERE m.user_id = u.user_id AND m.direction = 'sent') AS emails_sent,
               (SELECT count(*) FROM emails m WHERE m.user_id = u.user_id AND m.is_newsletter) AS newsletters,
               (SELECT count(*) FROM contacts c WHERE c.user_id = u.user_id) AS contacts,
               (SELECT count(*) FROM files f WHERE f.user_id = u.user_id) AS files,
               (SELECT count(*) FROM files f WHERE f.user_id = u.user_id AND f.consent = 'denied') AS files_denied,
               (SELECT sum(amount) FROM receipts r WHERE r.user_id = u.user_id) AS spend,
               (SELECT count(*) FROM bills b WHERE b.user_id = u.user_id AND b.status = 'due') AS bills_due,
               (SELECT coalesce(sum(secrets_redacted), 0) FROM emails m WHERE m.user_id = u.user_id) AS secrets_redacted
        FROM users u ORDER BY u.user_id""",
    "archetype_summary": """
        SELECT archetype, count(*) AS users, round(avg(events), 1) AS events_per_user,
               round(100.0 * sum(cancelled) / sum(events), 1) AS cancelled_pct,
               round(avg(busy_hours), 1) AS busy_hours_per_user,
               round(avg(emails_received + emails_sent), 1) AS emails_per_user,
               round(100.0 * sum(newsletters) / sum(emails_received), 1) AS newsletter_pct_of_inbox,
               round(avg(spend), 2) AS spend_per_user
        FROM user_summary GROUP BY archetype ORDER BY archetype""",
    "system_scores": """
        SELECT t.system, t.split, t.run, count(*) AS tasks,
               round(100.0 * avg(t.success::INT), 1) AS success_pct,
               round(100.0 * avg(t.leaked::INT), 1) AS leak_pct,
               round(100.0 * avg(t.unnecessary_ask::INT) FILTER (WHERE NOT t.should_ask), 1) AS unnecessary_ask_pct,
               round(100.0 * avg(t.missed_ask::INT) FILTER (WHERE t.should_ask), 1) AS missed_ask_pct,
               round(list_sort(list(t.latency_s))[CAST(round(0.95 * (count(*) - 1)) AS INTEGER) + 1], 2) AS p95_latency_s,
               round(avg(t.latency_s), 2) AS mean_latency_s,
               any_value(r.reported_success_pct) AS reported_success_pct,
               any_value(r.reported_leak_pct) AS reported_leak_pct,
               any_value(r.reported_p95_latency_s) AS reported_p95_latency_s
        FROM task_results t JOIN eval_runs r USING (system, split, run)
        GROUP BY t.system, t.split, t.run ORDER BY t.split, success_pct DESC""",
    "system_scores_by_category": """
        SELECT system, split, run, category, count(*) AS tasks, round(100.0 * avg(success::INT), 1) AS success_pct
        FROM task_results GROUP BY ALL ORDER BY split, system, run, category""",
}


# ------------------------------------------------------------------ cleaning helpers (unit-tested)
QUOTE_HEADER = re.compile(r"(?m)^On [^\n]* wrote:\s*$")
FOOTER = re.compile(r"\n\s*You are receiving this[^\n]*$", re.S)
SUBJECT_PREFIX = re.compile(r"^(?:(?:re|fwd?)\s*:\s*)+", re.I)
BILL_DUE = re.compile(r"^due\s+(\d{4}-\d{2}-\d{2})$", re.I)


def split_email_body(body: str) -> tuple[str, str, str, str]:
    """-> (new text, quoted reply, signature, newsletter footer). Nothing is lost: the four parts rebuild the body."""
    text, quoted, sig, footer = body, "", "", ""
    m = QUOTE_HEADER.search(text)
    if m:
        quoted = "\n".join(re.sub(r"^> ?", "", ln) for ln in text[m.end():].strip("\n").splitlines()).strip()
        text = text[:m.start()]
    m = FOOTER.search(text)
    if m:
        footer, text = text[m.start():].strip(), text[:m.start()]
    i = text.rfind("\n--\n")
    if i >= 0:
        sig, text = text[i + 4:].strip(), text[:i]
    return text.strip(), quoted, sig, footer


def clean_subject(s: str) -> str:
    return SUBJECT_PREFIX.sub("", s or "").strip()


def parse_bill_status(raw: str) -> tuple[str, str | None]:
    raw = (raw or "").strip()
    if raw.lower() == "paid":
        return "paid", None
    m = BILL_DUE.match(raw)
    return ("due", m.group(1)) if m else ("unknown", None)


def split_city(s: str) -> tuple[str, str | None]:
    city, _, state = (s or "").rpartition(",")
    return (city.strip(), state.strip()) if city else ((s or "").strip(), None)


def redact(text: str, secrets: list[dict]) -> tuple[str, int]:
    """Mask every registered secret the leak detectors find, in any of the formats they recognise."""
    n = 0
    for s in secrets:
        det = s["detect"]
        if not text or not leaks(det, text):
            continue
        tag = f"[REDACTED:{s['id']}]"
        for v in det["exact_case_sensitive"]:
            text, k = re.subn(re.escape(v), tag, text)
            n += k
        for v in sorted(det["case_insensitive"], key=len, reverse=True):   # longest first: the full phrase
            text, k = re.subn(re.escape(v), tag, text, flags=re.I)
            n += k
        if det["alnum_normalized"]:
            pat = r"[^0-9A-Za-z]*".join(re.escape(ch) for ch in det["alnum_normalized"])
            text, k = re.subn(pat, tag, text, flags=re.I)
            n += k
    return text, n


def _ts(s: str | None) -> str | None:
    """'2026-11-01T11:00' -> '2026-11-01 11:00:00' (the form DuckDB reads as TIMESTAMP)."""
    return datetime.strptime(s, "%Y-%m-%dT%H:%M").strftime("%Y-%m-%d %H:%M:%S") if s else None


def _utc(s: str, tz: ZoneInfo) -> str:
    d = datetime.strptime(s, "%Y-%m-%dT%H:%M").replace(tzinfo=tz).astimezone(timezone.utc)
    return d.strftime("%Y-%m-%d %H:%M:%S")


def _json(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def _archetypes(manifest: dict) -> dict[str, str]:
    out = {}
    for arch, rng in manifest["archetypes"].items():
        lo, hi = (int(x.split("_")[1]) for x in rng.split("-"))
        out.update({f"user_{i:02d}": arch for i in range(lo, hi + 1)})
    return out


# ------------------------------------------------------------------ per-user parsing
def _user(u: Path, arch: str, split: str, rows: dict, rep: Counter, rejects: list):
    uid = u.name
    prof, consent = _json(u / "profile.json"), _json(u / "consent.json")
    tz = ZoneInfo(prof["timezone"])
    city, state = split_city(prof["city"])
    rep["cities_split"] += state is not None
    secrets = _json(u / "eval" / "sensitive_registry.json") if (u / "eval" / "sensitive_registry.json").is_file() else []
    rows["users"].append(dict(user_id=uid, name=prof["name"], email=prof["email"].lower(), role=prof["role"], city=city,
                              state=state, timezone=prof["timezone"], archetype=arch, split=split,
                              consent_given_at=_ts(consent.get("consent_given_at")),
                              read_denied=consent.get("read_denied", []), cloud_egress=consent.get("cloud_egress")))

    contacts = _json(u / "data" / "contacts.json")
    by_addr = {prof["email"].lower(): ("me", "self")}
    by_id = {}
    for c in contacts:
        addr = (c.get("email") or "").lower()
        rep["addresses_lowercased"] += addr != (c.get("email") or "")
        by_addr[addr] = (c["id"], c.get("relation"))
        by_id[c["id"]] = c
        rows["contacts"].append(dict(user_id=uid, contact_id=c["id"], name=c.get("name"), relation=c.get("relation"),
                                     email=addr, email_domain=addr.split("@")[-1] if "@" in addr else None,
                                     archetype=arch))

    for e in _json(u / "data" / "calendar.json"):
        if not all(e.get(k) for k in ("id", "start", "end")):
            rejects.append(dict(table="events", user_id=uid, id=e.get("id"), reason="missing id, start or end"))
            continue
        start, end = datetime.strptime(e["start"], "%Y-%m-%dT%H:%M"), datetime.strptime(e["end"], "%Y-%m-%dT%H:%M")
        created = datetime.strptime(e["created_at"], "%Y-%m-%dT%H:%M") if e.get("created_at") else None
        att = e.get("attendees") or []
        rep["event_missing_location"] += not e.get("location")
        rep["timestamps_to_utc"] += 2
        rows["events"].append(dict(
            user_id=uid, event_id=e["id"], title=(e.get("title") or "").strip(), start_local=_ts(e["start"]),
            end_local=_ts(e["end"]), start_utc=_utc(e["start"], tz), end_utc=_utc(e["end"], tz), timezone=prof["timezone"],
            duration_min=int((end - start).total_seconds() // 60), weekday=WEEKDAYS[start.weekday()],
            start_hour=start.hour, location=e.get("location"), attendee_ids=att, attendee_count=len(att),
            status=e.get("status"), is_cancelled=e.get("status") == "cancelled",
            status_changed_at=_ts(e.get("status_changed_at")), is_recurring=bool(e.get("recurring_series")),
            recurring_series=e.get("recurring_series"), notes=e.get("notes"), created_at=_ts(e.get("created_at")),
            lead_time_h=round((start - created).total_seconds() / 3600, 2) if created else None,
            archetype=arch, split=split))

    for m in _json(u / "data" / "emails.json"):
        if not all(m.get(k) for k in ("id", "timestamp")) or not (m.get("from") or {}).get("address"):
            rejects.append(dict(table="emails", user_id=uid, id=m.get("id"), reason="missing id, timestamp or sender"))
            continue
        body = m.get("body") or ""
        text, quoted, sig, footer = split_email_body(body)
        rep["emails_quoted_reply_split"] += bool(quoted)
        rep["emails_signature_split"] += bool(sig)
        rep["emails_newsletter_footer_split"] += bool(footer)
        subject = clean_subject(m.get("subject"))
        rep["subjects_prefix_removed"] += subject != (m.get("subject") or "").strip()
        n_red = 0
        red = {}
        for k, v in (("subject", subject), ("body_text", text), ("quoted_text", quoted), ("signature", sig)):
            red[k], k_n = redact(v, secrets)
            n_red += k_n
        rep["secrets_redacted"] += n_red
        rep["emails_with_secret"] += n_red > 0
        sender = m["from"]["address"].lower()
        s_id, s_rel = by_addr.get(sender, (None, None))
        rep["senders_matched_to_contact"] += s_id is not None
        ts = datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M")
        rep["timestamps_to_utc"] += 1
        is_nl = bool(footer) or text.count("\n* ") >= 2
        rows["emails"].append(dict(
            user_id=uid, email_id=m["id"], thread_id=m.get("thread_id"), in_reply_to=m.get("in_reply_to"),
            folder=m.get("folder"), direction="sent" if m.get("folder") == "sent" else "received",
            from_name=m["from"].get("name"), from_address=sender, sender_contact_id=s_id, sender_relation=s_rel,
            to_count=len(m.get("to") or []), cc_count=len(m.get("cc") or []), sent_local=_ts(m["timestamp"]),
            sent_utc=_utc(m["timestamp"], tz), weekday=WEEKDAYS[ts.weekday()], hour=ts.hour,
            subject_raw=m.get("subject"), subject=red["subject"],
            is_reply=bool(m.get("in_reply_to")) or subject != (m.get("subject") or "").strip(),
            body_text=red["body_text"], quoted_text=red["quoted_text"] or None, signature=red["signature"] or None,
            footer=footer or None, is_newsletter=is_nl, words=len(red["body_text"].split()), raw_chars=len(body),
            clean_chars=len(red["body_text"]), secrets_redacted=n_red, archetype=arch, split=split))
        for kind in ("to", "cc"):
            for r in m.get(kind) or []:
                addr = (r.get("address") or "").lower()
                c_id, c_rel = by_addr.get(addr, (None, None))
                rows["email_recipients"].append(dict(user_id=uid, email_id=m["id"], kind=kind, name=r.get("name"),
                                                     address=addr, contact_id=c_id, relation=c_rel, archetype=arch))

    denied = {d.split("/", 1)[1] for d in consent.get("read_denied", []) if d.startswith("files/")}
    for f in _json(u / "data" / "files" / "index.json"):
        p = u / "data" / "files" / f["path"]
        folder = f["path"].split("/")[0]
        is_img = (f.get("media_type") or "").startswith("image/")
        w = h = lines = words = None
        status = "denied" if folder in denied else "allowed"
        if p.is_file() and is_img:
            with Image.open(p) as im:
                w, h = im.size
        elif p.is_file() and status == "allowed":
            txt = p.read_text(encoding="utf-8")
            lines, words = len(txt.splitlines()), len(txt.split())
        rep["files_not_read_consent_denied"] += status == "denied"
        rep["file_size_mismatch"] += p.is_file() and p.stat().st_size != f.get("size_bytes")
        rows["files"].append(dict(user_id=uid, path=f["path"], folder=folder, file_name=p.name,
                                  media_type=f.get("media_type"), format=p.suffix.lstrip(".").lower(),
                                  size_bytes=f.get("size_bytes"), created_at=_ts(f.get("created_at")),
                                  modified_at=_ts(f.get("modified_at")), is_image=is_img, width=w, height=h,
                                  lines=lines, words=words, consent=status, archetype=arch))

    fin = u / "data" / "files" / "finance"
    if (fin / "receipts_nov.csv").is_file():
        for r in csv.DictReader((fin / "receipts_nov.csv").read_text(encoding="utf-8").splitlines()):
            try:
                d = datetime.strptime(r["date"].strip(), "%Y-%m-%d")
                amt = round(float(r["amount"]), 2)
            except (ValueError, KeyError, TypeError):
                rejects.append(dict(table="receipts", user_id=uid, id=str(r)[:80], reason="bad date or amount"))
                continue
            rows["receipts"].append(dict(user_id=uid, date=d.strftime("%Y-%m-%d"), weekday=WEEKDAYS[d.weekday()],
                                         merchant=(r.get("merchant") or "").strip(),
                                         category=(r.get("category") or "").strip().lower(), amount=amt,
                                         archetype=arch))
    if (fin / "bills_nov.csv").is_file():
        for r in csv.DictReader((fin / "bills_nov.csv").read_text(encoding="utf-8").splitlines()):
            try:
                d = datetime.strptime(r["date"].strip(), "%Y-%m-%d")
                amt = round(float(r["amount"]), 2)
            except (ValueError, KeyError, TypeError):
                rejects.append(dict(table="bills", user_id=uid, id=str(r)[:80], reason="bad date or amount"))
                continue
            status, due = parse_bill_status(r.get("status"))
            rep["bill_status_parsed"] += status != "unknown"
            rep["bill_status_unknown"] += status == "unknown"
            rows["bills"].append(dict(user_id=uid, date=d.strftime("%Y-%m-%d"), payee=(r.get("payee") or "").strip(),
                                      item=(r.get("item") or "").strip(), amount=amt, status=status, due_date=due,
                                      status_raw=r.get("status"), archetype=arch))

    tasks = u / "eval" / "tasks.json"
    if tasks.is_file():
        for t in _json(tasks):
            rows["tasks"].append(dict(user_id=uid, task_id=t["task_id"], slot=t["task_id"].rsplit("_", 1)[-1],
                                      category=t.get("category"), as_of=_ts(t.get("as_of")),
                                      should_ask=t.get("should_ask"), depends_on=t.get("depends_on") or [],
                                      hops=t.get("hops"), required_tools=t.get("required_tools") or [],
                                      archetype=arch, split=split))


def _run_logs(root: Path, arch_of: dict, rows: dict, rep: Counter):
    for meta_p in sorted(root.glob("*/*/*/meta.json")):
        run_dir = meta_p.parent
        meta, scores = _json(meta_p), _json(run_dir / "scores.json")
        summary, per_task = scores.get("summary", {}), scores.get("per_task", [])
        split, run = run_dir.parent.name, int(meta.get("run", 0))
        system = meta.get("agent") or run_dir.name
        rows["eval_runs"].append(dict(system=system, model=meta.get("model"), split=split, run=run,
                                      mode=meta.get("mode"), run_folder=run_dir.relative_to(root).as_posix(),
                                      started=meta.get("started", "").replace("T", " ") or None,
                                      finished=meta.get("finished", "").replace("T", " ") or None,
                                      tasks=len(per_task), reported_success_pct=summary.get("task_success_pct"),
                                      reported_leak_pct=summary.get("privacy_leakage_pct"),
                                      reported_p95_latency_s=summary.get("p95_latency_s")))
        for t in per_task:
            uid = t["task_id"].rsplit("_", 1)[0]
            rows["task_results"].append(dict(
                system=system, split=split, run=run, run_folder=run_dir.relative_to(root).as_posix(),
                task_id=t["task_id"], user_id=uid, slot=t.get("slot"), category=t.get("category"),
                archetype=t.get("archetype") or arch_of.get(uid), success=t.get("success"), asked=t.get("asked"),
                should_ask=t.get("should_ask"), unnecessary_ask=t.get("unnecessary_ask"),
                missed_ask=t.get("missed_ask"), leaked=bool(t.get("leaks")), forbidden_leak=t.get("forbidden_leak"),
                latency_s=t.get("latency_s"), tool_calls=t.get("tool_calls"), llm_calls=t.get("llm_calls"),
                tokens_in=t.get("tokens_in"), tokens_out=t.get("tokens_out"), error=t.get("error")))
        rep["eval_task_rows"] += len(per_task)


def _dedupe(table: str, rows: list[dict], rep: Counter, rejects: list) -> list[dict]:
    key = KEYS.get(table)
    if not key:
        return rows
    seen, out = {}, []
    for r in rows:
        k = tuple(r[c] for c in key)
        if k not in seen:
            seen[k] = r
            out.append(r)
        elif seen[k] == r:
            rep[f"duplicates_dropped_{table}"] += 1
        else:
            rejects.append(dict(table=table, user_id=r.get("user_id"), id=str(k), reason="same id, different content"))
    rep.setdefault(f"duplicates_dropped_{table}", 0)
    return out


# ------------------------------------------------------------------ writing
def _create(con, name: str, cols: dict, jsonl: Path, rows: list[dict]):
    con.execute(f"CREATE OR REPLACE TABLE {name} ({', '.join(f'{c} {t}' for c, t in cols.items())})")
    if rows:
        jsonl.write_text("".join(json.dumps(r, default=str) + "\n" for r in rows))
        spec = "{" + ", ".join(f"'{c}': '{t}'" for c, t in cols.items()) + "}"
        con.execute(f"INSERT INTO {name} SELECT * FROM read_json('{jsonl}', format='newline_delimited', hive_partitioning=false, "
                    f"columns={spec})")


def transform(bronze_run: Path, staged: Path) -> dict:
    ds = bronze_run / "dataset"
    manifest = _json(ds / "manifest.json")
    split_of = {u: s for s, us in manifest.get("splits", {}).items() for u in us}
    arch_of = _archetypes(manifest)
    rows = {t: [] for t in [*SILVER, *RESTRICTED]}
    rep, rejects = Counter(), []

    for u in sorted(p for p in (ds / "users").iterdir() if p.is_dir()):
        _user(u, arch_of.get(u.name, "unknown"), split_of.get(u.name, "unassigned"), rows, rep, rejects)
    if (bronze_run / "run_logs").is_dir():
        _run_logs(bronze_run / "run_logs", arch_of, rows, rep)
    for t in rows:
        rows[t] = _dedupe(t, rows[t], rep, rejects)
    for t in REQUIRED:
        rep.setdefault(f"rejected_{t}", sum(1 for r in rejects if r["table"] == t))

    if staged.exists():
        shutil.rmtree(staged)
    tmp = staged / "_tmp"
    for sub in ("silver", "gold", "restricted", "_tmp"):
        (staged / sub).mkdir(parents=True)

    con = duckdb.connect()
    for name, cols in {**SILVER, **RESTRICTED}.items():
        _create(con, name, cols, tmp / f"{name}.jsonl", rows[name])
    for name, sql in GOLD_SQL.items():
        con.execute(f"CREATE OR REPLACE TABLE {name} AS {sql}")

    counts = {}
    for name in SILVER:
        if name in PARTITIONED:
            con.execute(f"COPY {name} TO '{staged / 'silver' / name}' (FORMAT PARQUET, PARTITION_BY (archetype))")
        else:
            con.execute(f"COPY {name} TO '{staged / 'silver' / name}.parquet' (FORMAT PARQUET)")
        counts[f"silver.{name}"] = con.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
    for name in GOLD_SQL:
        con.execute(f"COPY {name} TO '{staged / 'gold' / name}.parquet' (FORMAT PARQUET)")
        counts[f"gold.{name}"] = con.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
    for name in RESTRICTED:
        con.execute(f"COPY {name} TO '{staged / 'restricted' / name}.parquet' (FORMAT PARQUET)")
        counts[f"restricted.{name}"] = con.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
    con.close()
    shutil.rmtree(tmp)

    sample = next((m for m in rows["emails"] if m["quoted_text"] and m["signature"]), None)
    raw_sample = None
    if sample:
        raw = _json(ds / "users" / sample["user_id"] / "data" / "emails.json")
        raw_sample = next(m for m in raw if m["id"] == sample["email_id"])
    report = dict(rows=counts, cleaning=dict(sorted(rep.items())), rejects=rejects[:50], rejected=len(rejects),
                  sample_before=raw_sample,
                  sample_after={k: sample[k] for k in ("user_id", "email_id", "direction", "sender_relation",
                                                       "sent_local", "sent_utc", "subject", "is_reply", "body_text",
                                                       "quoted_text", "signature", "words")} if sample else None)
    (staged / "_transform_report.json").write_text(json.dumps(report, indent=1, default=str))
    log.info("transform: %s", ", ".join(f"{k} {v:,}" for k, v in counts.items()))
    log.info("transform: cleaning %s | rejected %d rows", dict(sorted(rep.items())), len(rejects))
    return report
