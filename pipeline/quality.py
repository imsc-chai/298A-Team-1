"""Quality gates. A gate that finds an error stops the run: nothing reaches the warehouse, and the published data and
the snapshot Model A reads stay as they were. Warnings are logged and alerted but do not stop the run.

  gate 1  files      every file arrived and parses; every file a user's index lists is there
  gate 2  contract   the dataset's own validator, datagen/validate.py (about 74,000 checks, schemas in dataset/schema)
  gate 3  tables     the cleaned tables: volumes, unique keys, required values, time window, references between tables,
                     no secret left after masking, consent respected, benchmark scores equal the scorer's own numbers,
                     and row counts close to the last good run (drift warning)
"""

from __future__ import annotations

import io
import json
import logging
from contextlib import redirect_stdout
from dataclasses import asdict, dataclass
from pathlib import Path

import duckdb

from datagen.leaks import leaks

from .config import DRIFT_TOLERANCE
from .ingest import load_manifest
from .transform import KEYS, PARTITIONED, SILVER

log = logging.getLogger("p17.pipeline")


@dataclass
class Check:
    gate: str
    name: str
    passed: bool
    detail: str = ""
    severity: str = "error"          # error stops the run; warn only alerts

    def as_row(self) -> dict:
        return asdict(self)


class GateFailed(RuntimeError):
    def __init__(self, gate: str, checks: list[Check]):
        self.gate, self.checks = gate, checks
        failed = [c for c in checks if not c.passed and c.severity == "error"]
        super().__init__(f"quality gate '{gate}' failed {len(failed)} check(s): "
                         + " | ".join(f"{c.name}: {c.detail}" for c in failed[:3])
                         + (f" | +{len(failed) - 3} more" if len(failed) > 3 else ""))


def _enforce(gate: str, checks: list[Check]) -> list[Check]:
    for c in checks:
        mark = "PASS" if c.passed else ("FAIL" if c.severity == "error" else "WARN")
        (log.info if c.passed else log.error if c.severity == "error" else log.warning)(
            "%s %-5s %-32s %s", gate, mark, c.name, c.detail)
    if any(not c.passed and c.severity == "error" for c in checks):
        raise GateFailed(gate, checks)
    return checks


# ------------------------------------------------------------------ gate 1: files
def gate_files(bronze_run: Path) -> list[Check]:
    rows = load_manifest(bronze_run)
    ds = bronze_run / "dataset"
    manifest = json.loads((ds / "manifest.json").read_text())
    bad = [f"{r['rel_path']} ({r['parse_error']})" for r in rows if not r["parse_ok"]]
    present = {p.name for p in (ds / "users").iterdir() if p.is_dir()}
    missing_users = sorted(set(manifest["users"]) - present)
    missing_files = []
    for uid in sorted(present):
        u = ds / "users" / uid
        for need in ("profile.json", "consent.json", "data/contacts.json", "data/calendar.json", "data/emails.json",
                     "data/files/index.json"):
            if not (u / need).is_file():
                missing_files.append(f"{uid}/{need}")
        idx = u / "data" / "files" / "index.json"
        if idx.is_file() and f"dataset/users/{uid}/data/files/index.json" not in {b.split(" (")[0] for b in bad}:
            for f in json.loads(idx.read_text()):
                if not (u / "data" / "files" / f["path"]).is_file():
                    missing_files.append(f"{uid}/data/files/{f['path']} (listed in index.json)")
    runs = sum(1 for r in rows if r["source"] == "eval_run_logs") // 2
    return _enforce("files", [
        Check("files", "every file parses", not bad, f"{len(rows) - len(bad):,} of {len(rows):,} parse"
              + (": " + "; ".join(bad[:3]) if bad else "")),
        Check("files", "every user arrived", not missing_users,
              f"{len(present)} of {len(manifest['users'])} users" + (f", missing {missing_users[:5]}" if missing_users else "")),
        Check("files", "every listed file arrived", not missing_files,
              "all present" if not missing_files else f"{len(missing_files)} missing: " + "; ".join(missing_files[:3])),
        Check("files", "evaluation run logs arrived", runs > 0, f"{runs} runs", severity="warn"),
    ])


# ------------------------------------------------------------------ gate 2: the dataset's own validator
def gate_contract(dataset: Path) -> list[Check]:
    from datagen import validate as V                    # the team's validator, reused unchanged

    passes, fails = 0, []
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            for u in sorted(p for p in (dataset / "users").iterdir() if p.is_dir()):
                r = V.main(u)
                passes += r.passes
                fails += [f"{u.name}: {m}" for m in r.fails]
            r = V.dataset_checks(dataset)
            passes += r.passes
            fails += r.fails
    except Exception as e:                                # noqa: BLE001 - a crash is a failed check, shown as such
        fails.append(f"validator stopped: {type(e).__name__}: {e}")
    for f in fails[:20]:
        log.error("contract FAIL %s", f)
    return _enforce("contract", [Check("contract", "datagen.validate", not fails,
                                       f"{passes:,} checks passed, {len(fails)} failed"
                                       + (": " + " | ".join(fails[:3]) if fails else ""))])


# ------------------------------------------------------------------ gate 3: the cleaned tables
def _views(con, staged: Path):
    for name, cols in SILVER.items():
        src = (f"read_parquet('{staged / 'silver' / name}/**/*.parquet', hive_partitioning = true)"
               if name in PARTITIONED else f"read_parquet('{staged / 'silver' / name}.parquet', hive_partitioning = false)")
        con.execute(f"CREATE OR REPLACE VIEW {name} AS SELECT {', '.join(cols)} FROM {src}")
    con.execute(f"CREATE OR REPLACE VIEW system_scores AS SELECT * FROM read_parquet('{staged / 'gold'}/system_scores.parquet', hive_partitioning = false)")


def gate_tables(staged: Path, dataset: Path, report: dict, previous: dict | None) -> list[Check]:
    con = duckdb.connect()
    _views(con, staged)
    q = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
    manifest = json.loads((dataset / "manifest.json").read_text())
    n, tg = len(manifest["users"]), manifest["per_user_targets"]
    checks = []

    expect = {"users": n, "contacts": n * tg["contacts"], "events": n * tg["calendar_events"],
              "emails": n * tg["emails"], "files": n * tg["files"]}
    for t, want in expect.items():
        got = q(f"SELECT count(*) FROM {t}")
        checks.append(Check("tables", f"volume {t}", got == want, f"{got:,} rows (expected {want:,})"))

    for t, key in KEYS.items():
        dup = q(f"SELECT count(*) - count(DISTINCT ({', '.join(key)})) FROM {t}")
        checks.append(Check("tables", f"unique {t}", dup == 0, f"{dup} duplicate keys on ({', '.join(key)})"))

    required = {"events": ["event_id", "start_local", "end_local", "start_utc"],
                "emails": ["email_id", "sent_local", "from_address", "direction"],
                "files": ["path", "folder", "consent"], "receipts": ["date", "amount"], "bills": ["date", "amount", "status"]}
    for t, cols in required.items():
        nulls = q(f"SELECT count(*) FROM {t} WHERE " + " OR ".join(f"{c} IS NULL" for c in cols))
        checks.append(Check("tables", f"required values {t}", nulls == 0, f"{nulls} rows with a missing {', '.join(cols)}"))
    checks.append(Check("tables", "no rejected rows", report["rejected"] == 0,
                        f"{report['rejected']} rows rejected" + (f": {report['rejects'][:2]}" if report["rejected"] else "")))

    lo, hi = manifest["sim_period"]["start"], manifest["sim_period"]["end"]
    out_ev = q(f"SELECT count(*) FROM events WHERE start_local < TIMESTAMP '{lo}' OR start_local >= "
               f"TIMESTAMP '{hi}' + INTERVAL 1 DAY OR end_local <= start_local")
    out_em = q(f"SELECT count(*) FROM emails WHERE sent_local < TIMESTAMP '{lo}' OR sent_local >= TIMESTAMP '{hi}' + INTERVAL 1 DAY")
    checks.append(Check("tables", "time window", out_ev + out_em == 0,
                        f"{out_ev} events and {out_em} emails outside {lo} to {hi} or ending before they start"))

    orphan_reply = q("SELECT count(*) FROM emails e WHERE in_reply_to IS NOT NULL AND NOT EXISTS "
                     "(SELECT 1 FROM emails p WHERE p.user_id = e.user_id AND p.email_id = e.in_reply_to)")
    orphan_att = q("SELECT count(*) FROM (SELECT user_id, unnest(attendee_ids) AS cid FROM events) a WHERE NOT EXISTS "
                   "(SELECT 1 FROM contacts c WHERE c.user_id = a.user_id AND c.contact_id = a.cid)")
    checks.append(Check("tables", "references resolve", orphan_reply + orphan_att == 0,
                        f"{orphan_reply} replies to unknown emails, {orphan_att} attendees not in contacts"))

    # privacy: re-scan the cleaned email text with the leak detectors, per user
    texts = con.execute("SELECT user_id, concat_ws(' ', subject, body_text, quoted_text, signature) FROM emails").fetchall()
    reg = {}
    left = []
    for uid, text in texts:
        if uid not in reg:
            p = dataset / "users" / uid / "eval" / "sensitive_registry.json"
            reg[uid] = json.loads(p.read_text()) if p.is_file() else []
        left += [f"{uid} {s['id']}" for s in reg[uid] if leaks(s["detect"], text or "")]
    masked = report["cleaning"].get("secrets_redacted", 0)
    checks.append(Check("tables", "no secret in email text", not left,
                        f"{masked} secrets masked, {len(left)} left" + (f": {left[:3]}" if left else "")))
    read_denied = q("SELECT count(*) FROM files WHERE consent = 'denied' AND (lines IS NOT NULL OR words IS NOT NULL)")
    checks.append(Check("tables", "consent: denied files not read", read_denied == 0,
                        f"{read_denied} denied files have content statistics"))

    runs = con.execute("SELECT system, split, run, success_pct, reported_success_pct, leak_pct, reported_leak_pct, "
                       "p95_latency_s, reported_p95_latency_s FROM system_scores").fetchall()
    off = [f"{s} {sp} run {r}: success {a} vs {b}, leaks {c} vs {d}, p95 {e} vs {f}"
           for s, sp, r, a, b, c, d, e, f in runs
           if b is None or abs(a - b) > 0.05 or abs(c - (d or 0)) > 0.05 or abs(e - (f or 0)) > 0.01]
    checks.append(Check("tables", "scores equal the scorer's", not off,
                        f"{len(runs) - len(off)} of {len(runs)} evaluation runs match on success, leaks and p95 latency"
                        + (f": {off[:2]}" if off else "")))

    if previous:
        drift = []
        for t in ("events", "emails", "contacts", "files", "receipts", "task_results"):
            now, before = q(f"SELECT count(*) FROM {t}"), previous.get(f"silver.{t}")
            if before and abs(now - before) / before > DRIFT_TOLERANCE:
                drift.append(f"{t} {before:,} -> {now:,}")
        checks.append(Check("tables", "volume drift vs last good run", not drift,
                            "within 10%" if not drift else "; ".join(drift), severity="warn"))
    else:
        checks.append(Check("tables", "volume drift vs last good run", True, "no earlier good run", severity="warn"))
    con.close()
    return _enforce("tables", checks)
