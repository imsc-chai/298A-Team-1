"""Every kind of input the pipeline is built for, fed to it one after another, with a report as proof.

    pipeline/.venv/bin/python -m pipeline.scenarios
    pipeline/.venv/bin/python -m pipeline.scenarios --quick

--quick skips the automated tests and makes 2 good runs at the start instead of 5.

Every scenario is a real run on the real output folder, pipeline/out, so each one is recorded in the warehouse
(schema ops) and shows in `python -m pipeline.monitor`. When the Prefect server is up, each run also appears in the
Prefect UI under its scenario name: green when it published, red when a gate blocked it. Corrupted copies are made
under pipeline/out/work and deleted after their run. The last scenario is a good run, so the warehouse and the
snapshot Model A reads end on good data.

Writes pipeline/out/scenarios/report.html (charts and the full table, for slides) and report.md (the same as text).
Each run's console output is kept in pipeline/out/scenarios/logs/.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import resource
import shutil
import statistics
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb

from .config import DEFAULT_SOURCE, ROOT, Paths, default_paths
from .corrupt import KINDS, corrupt
from .ingest import load_manifest
from .monitor import now

USER = "user_26"
PREFECT_HEALTH = "http://127.0.0.1:4200/api/health"
EDIT_LINE = "Quick update: I am running ten minutes late, please save me a seat."
GATE_WORDS = {"gate_files": "gate 1 (files)", "gate_contract": "gate 2 (contract)", "gate_tables": "gate 3 (tables)"}
TEST_WORDS = {
    "test_email_split_newsletter_footer": "A newsletter footer is split off from the email text",
    "test_email_split_reply_and_signature": "A quoted reply and a signature are split off from the email text",
    "test_full_run_then_corrupted_runs_are_blocked": "A full run publishes; a pasted secret and a missing file are "
                                                     "then blocked, and the warehouse keeps the good data",
    "test_overlapping_runs_wait_for_each_other": "Two runs started together wait for each other and both end correctly",
    "test_redact_catches_every_format": "A secret is masked in every format it can be written in",
    "test_small_cleaners": "Subjects, bill status and city names are cleaned",
    "test_transient_failure_is_retried": "A failure while copying files is retried and the run completes",
}
FINGERPRINT_SQL = """SELECT (SELECT count(*) FROM silver.users), (SELECT count(*) FROM silver.events),
    (SELECT count(*) FROM silver.emails), (SELECT count(*) FROM silver.receipts),
    (SELECT sum(hash(user_id, email_id, body_text)) FROM silver.emails),
    (SELECT sum(hash(user_id, event_id, title, start_utc)) FROM silver.events),
    (SELECT sum(hash(user_id, date, amount)) FROM silver.receipts)"""


@dataclass
class Scenario:
    sid: str
    group: str
    name: str
    fed: str
    expect: str                      # published | blocked:<step> | error | retried:<step> | together
    kind: str | None = None          # a corruption kind, "edit", "missing", or None for the real dataset
    env: dict = field(default_factory=dict)
    # filled in by the run
    labels: list = field(default_factory=list)
    records: list = field(default_factory=list)
    what: str | None = None
    ok: bool = False
    result: str = ""
    seconds: float = 0.0
    changes: dict = field(default_factory=dict)


def plan(good_runs: int) -> list[Scenario]:
    s = [Scenario("", "Good data", f"good run {i + 1}", "The real dataset: 50 users, 1,185 files", "published")
         for i in range(good_runs)]
    s.append(Scenario("", "New data", "edited email", f"{USER} edits one email, so one file changed",
                      "published", kind="edit"))
    s.append(Scenario("", "New data", "good run after the edit", "The real dataset again", "published"))
    for k in ("missing-file", "broken-json", "drop-user", "empty-file", "bad-encoding", "fake-image"):
        s.append(Scenario("", "Broken files", k, KINDS[k], "blocked:gate_files", kind=k))
    for k in ("secret", "duplicate-id", "bad-time", "missing-field", "wrong-type", "real-address", "double-booking",
              "extra-email", "future-event"):
        s.append(Scenario("", "Bad content", k, KINDS[k], "blocked:gate_contract", kind=k))
    s.append(Scenario("", "Bad values after cleaning", "decimal-comma", KINDS["decimal-comma"], "blocked:gate_tables",
                      kind="decimal-comma"))
    s.append(Scenario("", "Failures around the data", "ingest hiccup", "One injected failure while copying the files",
                      "retried:ingest", env={"P17_INJECT_TRANSIENT": "ingest"}))
    s.append(Scenario("", "Failures around the data", "warehouse hiccup", "One injected failure while loading DuckDB",
                      "retried:load_warehouse", env={"P17_INJECT_TRANSIENT": "load_warehouse"}))
    s.append(Scenario("", "Failures around the data", "source missing", "A source folder that does not exist",
                      "error", kind="missing"))
    s.append(Scenario("", "Failures around the data", "two runs at once",
                      "A scheduled run and a manual run start at the same moment", "together"))
    s.append(Scenario("", "Good data", "good run (final)", "The real dataset, so the suite ends on good data",
                      "published"))
    for i, sc in enumerate(s, 1):
        sc.sid = f"S{i:02d}"
    return s


# ------------------------------------------------------------------ inputs
def edited_copy(paths: Paths) -> tuple[Path, str]:
    """A valid change: one sentence added to the top of one email. The contract still holds."""
    dest = paths.work / f"source_edit_{USER}"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(DEFAULT_SOURCE, dest)
    u = dest / "users" / USER
    emails = json.loads((u / "data" / "emails.json").read_text())
    planted = {w for s in json.loads((u / "eval" / "sensitive_registry.json").read_text()) for w in s["appears_in"]}
    m = next(x for x in emails if x["folder"] == "inbox" and not x["in_reply_to"] and x["id"] not in planted)
    m["body"] = f"{EDIT_LINE}\n\n{m['body']}"
    (u / "data" / "emails.json").write_text(json.dumps(emails, indent=1, ensure_ascii=False))
    return dest, f"email {m['id']} ('{m['subject']}') now starts with a new sentence"


def prepare(sc: Scenario, paths: Paths) -> Path:
    if sc.kind is None:
        return DEFAULT_SOURCE
    if sc.kind == "missing":
        return paths.work / "no_such_export"
    if sc.kind == "edit":
        src, sc.what = edited_copy(paths)
        return src
    src, sc.what = corrupt(USER, sc.kind)
    return src


# ------------------------------------------------------------------ running
def prefect_up() -> bool:
    try:
        with urllib.request.urlopen(PREFECT_HEALTH, timeout=2) as r:
            return r.status == 200
    except Exception:                                     # noqa: BLE001 - any failure means "not reachable"
        return False


def launch(label: str, source: Path, env: dict, prefect: bool, log: Path) -> subprocess.Popen:
    mod = ["pipeline.flow", "--once"] if prefect else ["pipeline.run"]
    out = log.open("w")
    p = subprocess.Popen([sys.executable, "-m", *mod, "--source", str(source), "--label", label], cwd=ROOT,
                         env={**os.environ, **env}, stdout=out, stderr=subprocess.STDOUT)
    p.log_file = out
    return p


def wait(procs: list[subprocess.Popen]) -> None:
    for p in procs:
        p.wait()
        p.log_file.close()


def find_records(paths: Paths, since: str, labels: list[str]) -> list[dict]:
    found = {}
    for ln in (paths.out / "runs.jsonl").read_text().splitlines():
        r = json.loads(ln)
        if r["started_at"] >= since and r["label"] in labels:
            found[r["label"]] = r
    return [found[lb] for lb in labels if lb in found]


def fingerprint(paths: Paths):
    """Row counts and content hashes of the main cleaned tables: equal fingerprints mean the same warehouse data."""
    if not paths.warehouse.is_file():
        return None
    for _ in range(15):
        try:
            con = duckdb.connect(str(paths.warehouse), read_only=True)
            try:
                return con.execute(FINGERPRINT_SQL).fetchone()
            finally:
                con.close()
        except duckdb.CatalogException:
            return None
        except duckdb.IOException:                        # a run (perhaps a scheduled one) is writing: wait
            time.sleep(2)
    raise RuntimeError("the warehouse stayed locked for 30 s")


def warehouse_value(paths: Paths, sql: str, args: list):
    con = duckdb.connect(str(paths.warehouse), read_only=True)
    try:
        return con.execute(sql, args).fetchone()[0]
    finally:
        con.close()


def change_summary(paths: Paths, run_id: str) -> dict:
    b = paths.bronze_run(run_id)
    if not (b / "_manifest.jsonl").is_file():
        return {}
    out: dict[str, int] = {}
    for r in load_manifest(b):
        out[r["change"]] = out.get(r["change"], 0) + 1
    return out


def published(paths: Paths, rec: dict) -> bool:
    return bool(rec.get("published")) and f"run_id={rec['run_id']}" in rec["published"]


def served_by(paths: Paths, rec: dict) -> bool:
    return paths.serving.is_symlink() and f"run_id={rec['run_id']}" in str(paths.serving.resolve())


def reason(rec: dict) -> str:
    """The failed check in plain words, without the gate boilerplate."""
    e = rec.get("error") or ""
    e = re.sub(r"^quality gate '\w+' failed \d+ check\(s\): ", "", e)
    e = re.sub(r"^datagen\.validate: [\d,]+ checks passed, \d+ failed: ", "", e)
    e = re.sub(r"^PipelineFailed: |^\w+Error: ", "", e)
    e = e.replace(str(ROOT) + "/", "").replace("dataset/users/", "")
    e = re.sub(r"\\{2,}", r"\\", e)                       # backslashes doubled by repr()
    m = re.search(r"(\d+) rows? rejected: \[\{'table': '(\w+)'.*?'reason': '([^']+)'", e)
    if m:
        e = f"{m.group(1)} {m.group(2)} row rejected while cleaning ({m.group(3)})"
    return e[:170] + ("..." if len(e) > 170 else "")


# ------------------------------------------------------------------ judging
def judge(sc: Scenario, paths: Paths, before, baseline: dict) -> None:
    recs = sc.records
    if len(recs) != len(sc.labels):
        sc.ok, sc.result = False, "No run record was written (see the log in pipeline/out/scenarios/logs)."
        return
    r = recs[0]
    sc.seconds = round(sum(x["duration_s"] or 0 for x in recs), 2)
    sc.changes = change_summary(paths, r["run_id"])
    after = fingerprint(paths)

    if sc.expect == "published":
        same_rows = baseline.get("rows") in (None, r["row_counts"])
        facts = ["Published."]
        if sc.kind == "edit":
            hit = warehouse_value(paths, "SELECT count(*) FROM silver.emails WHERE user_id = ? AND body_text LIKE ?",
                                  [USER, f"%{EDIT_LINE}%"])
            changed = sc.changes.get("changed", 0)
            ok = r["status"] == "success" and published(paths, r) and hit == 1 and changed == 1 and same_rows
            facts += [f"{changed} file changed since the last run, the rest unchanged.",
                      f"The new sentence is in the warehouse ({hit} email)." if hit == 1 else
                      "The new sentence is NOT in the warehouse.", "Same row counts as every good run."]
        else:
            same_data = baseline.get("print") in (None, after)
            ok = r["status"] == "success" and published(paths, r) and same_rows and same_data
            if baseline.get("print") is None and ok:
                baseline.update(rows=r["row_counts"], print=after)
            unchanged, changed = sc.changes.get("unchanged"), sc.changes.get("changed", 0)
            facts.append("Same row counts and the same content as every good run." if same_rows and same_data else
                         "Tables DIFFER from the first good run.")
            if unchanged:
                facts.append(f"{unchanged:,} of {r['files']:,} files unchanged since the last run"
                             + (f", {changed} changed back." if changed else "."))
        if r["status"] != "success":
            facts = [f"Did not publish: {r['status']} at {r['failed_step']}: {reason(r)}"]
        sc.ok, sc.result = ok, " ".join(facts)

    elif sc.expect.startswith("blocked:"):
        gate = sc.expect.split(":", 1)[1]
        untouched = before == after
        ok = (r["status"] == "failed" and r["failed_step"] == gate and not published(paths, r)
              and not served_by(paths, r) and untouched and bool(r["alerts"]))
        sc.ok = ok
        sc.result = (f"Stopped at {GATE_WORDS.get(r['failed_step'], r['failed_step'])}: {reason(r)}. "
                     + ("Nothing published, warehouse unchanged, alert raised." if ok else
                        f"CHECK: status {r['status']}, published {published(paths, r)}, warehouse unchanged "
                        f"{untouched}, alerts {len(r['alerts'])}."))

    elif sc.expect == "error":
        untouched = before == after
        attempts = next((s["attempts"] for s in r["steps"] if s["step"] == r["failed_step"]), 0)
        sc.ok = r["status"] == "error" and not published(paths, r) and untouched and bool(r["alerts"])
        sc.result = (f"Stopped at {r['failed_step']} after {attempts} attempts: {reason(r)}. "
                     + ("Nothing published, warehouse unchanged, alert raised." if sc.ok else "CHECK the record."))

    elif sc.expect.startswith("retried:"):
        step = sc.expect.split(":", 1)[1]
        attempts = next((s["attempts"] for s in r["steps"] if s["step"] == step), 0)
        sc.ok = r["status"] == "success" and attempts == 2 and published(paths, r)
        sc.result = (f"{step} failed once, was retried, and the run published ({attempts} attempts)." if sc.ok else
                     f"CHECK: status {r['status']}, {step} attempts {attempts}.")

    else:  # together
        a, b = sorted(recs, key=lambda x: x["started_at"])
        apart = a["finished_at"] <= b["started_at"]
        sc.ok = all(x["status"] == "success" for x in recs) and apart
        sc.seconds = round(max(x["duration_s"] for x in recs), 2)
        sc.result = ("Both published. The second waited for the first: no overlap." if sc.ok else
                     f"CHECK: statuses {[x['status'] for x in recs]}, apart {apart}.")


# ------------------------------------------------------------------ tests
def run_tests() -> dict:
    t0 = time.time()
    p = subprocess.run([sys.executable, "pipeline/tests/test_pipeline.py"], cwd=ROOT, capture_output=True, text=True,
                       timeout=900)
    passed = re.findall(r"^PASS (\w+)$", p.stdout, flags=re.M)
    src = (ROOT / "pipeline" / "tests" / "test_pipeline.py").read_text()
    names = sorted(set(re.findall(r"^def (test_\w+)\(", src, flags=re.M)))
    return dict(ok=p.returncode == 0, seconds=round(time.time() - t0, 1),
                tests=[dict(name=n, words=TEST_WORDS.get(n, n), passed=n in passed) for n in names],
                tail="" if p.returncode == 0 else (p.stdout + p.stderr)[-1500:])


# ------------------------------------------------------------------ report
def outcome(rec: dict) -> str:
    return {"success": "published", "failed": "blocked"}.get(rec["status"], "error")


def facts(plan_: list[Scenario], tests: dict | None, peak_mb: float, prefect: bool) -> dict:
    good = [sc.records[0] for sc in plan_ if sc.group == "Good data" and sc.records and sc.ok]
    bad = [sc for sc in plan_ if sc.expect.startswith("blocked:")]
    secs = [r["duration_s"] for r in good]
    steps: dict[str, list] = {}
    for r in good:
        for s in r["steps"]:
            steps.setdefault(s["step"], []).append(s["duration_s"])
    blocked_secs = [sc.seconds for sc in bad if sc.records]
    try:
        ram_gb = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    except (ValueError, OSError):
        ram_gb = None
    return dict(
        n=len(plan_), ok=sum(sc.ok for sc in plan_), bad=len(bad), bad_ok=sum(sc.ok for sc in bad),
        bad_published=sum(1 for sc in bad for r in sc.records if published(default_paths(), r)),
        by_gate={g: sum(1 for sc in bad if sc.expect == f"blocked:{g}") for g in GATE_WORDS},
        good_n=len(secs), median=statistics.median(secs) if secs else 0, fastest=min(secs, default=0),
        slowest=max(secs, default=0), files=good[0]["files"] if good else 0, mb=good[0]["mb"] if good else 0,
        blocked_median=statistics.median(blocked_secs) if blocked_secs else 0,
        steps={k: statistics.median(v) for k, v in steps.items()}, peak_mb=peak_mb, ram_gb=ram_gb,
        tests=tests, prefect=prefect,
        when=datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%a %d %b %Y, %I:%M %p PT"))


def write_markdown(path: Path, plan_: list[Scenario], f: dict) -> None:
    t = f["tests"]
    lines = [f"# Data pipeline: scenario report", "", f"Run {f['when']} with `python -m pipeline.scenarios`.", "",
             f"- **{f['ok']} of {f['n']} scenarios behaved as expected.**",
             f"- **{f['bad_ok']} of {f['bad']} bad feeds were stopped** before the warehouse; {f['bad_published']} "
             f"were published. Gate 1 stopped {f['by_gate']['gate_files']}, gate 2 "
             f"{f['by_gate']['gate_contract']}, gate 3 {f['by_gate']['gate_tables']}.",
             f"- **A good run takes {f['median']:.1f} s** (median of {f['good_n']}, {f['fastest']:.1f} to "
             f"{f['slowest']:.1f} s) for {f['files']:,} files, {f['mb']:.1f} MB. A bad feed is stopped in "
             f"{f['blocked_median']:.1f} s (median).",
             f"- **Peak memory of one run: {f['peak_mb']:.0f} MB**"
             + (" (Prefect client included)" if f["prefect"] else "")
             + (f"; this machine has {f['ram_gb']:.0f} GB." if f["ram_gb"] else ".")]
    if t:
        lines.append(f"- **{sum(x['passed'] for x in t['tests'])} of {len(t['tests'])} automated tests pass** "
                     f"({t['seconds']:.0f} s).")
    lines += ["", "| # | Group | Scenario | What was fed | Expected | What happened | Seconds | As expected |",
              "|---|---|---|---|---|---|---|---|"]
    for sc in plan_:
        exp = expected_words(sc)
        lines.append(f"| {sc.sid} | {sc.group} | {sc.name} | {md(sc.fed)} | {exp} | {md(sc.result)} | "
                     f"{sc.seconds:.1f} | {'yes' if sc.ok else '**NO**'} |")
    if t:
        lines += ["", "## Automated tests", "", "| Test | What it checks | Result |", "|---|---|---|"]
        lines += [f"| `{x['name']}` | {x['words']} | {'pass' if x['passed'] else '**FAIL**'} |" for x in t["tests"]]
    lines += ["", "## Where the time goes in a good run (median seconds)", "", "| Step | Seconds |", "|---|---|"]
    lines += [f"| {k} | {v:.2f} |" for k, v in sorted(f["steps"].items(), key=lambda kv: -kv[1])]
    lines += ["", "## What this does not prove", ""] + [f"- {x}" for x in LIMITS]
    path.write_text("\n".join(lines) + "\n")


def md(s: str) -> str:
    return s.replace("|", "\\|").replace("\n", " ")


def expected_words(sc: Scenario) -> str:
    if sc.expect == "published":
        return "published"
    if sc.expect.startswith("blocked:"):
        return f"blocked at {GATE_WORDS[sc.expect.split(':', 1)[1]]}"
    if sc.expect.startswith("retried:"):
        return "retried, then published"
    if sc.expect == "error":
        return "stopped, nothing published"
    return "both publish, one after the other"


LIMITS = [
    "Secrets are found only if they are registered: a new, made-up card number pasted into an email is not caught.",
    "A value that is wrong but well formed (a receipt of 32.80 instead of 3.28) passes: no check can know the true "
    "amount.",
    "The contract fixes each user's counts (150 emails, 90 events), so a feed that grows is blocked (see "
    "extra-email). A live feed would need ranges instead of exact counts.",
    "Measured on one laptop with 50 users. Larger volumes were not tested.",
]


def bar_path(x: float, y: float, w: float, h: float, r: float = 4) -> str:
    """A bar square at the baseline (left) with 4 px rounded corners at its data end (right)."""
    r = min(r, w, h / 2)
    return (f"M{x:.1f},{y:.1f} h{w - r:.1f} a{r},{r} 0 0 1 {r},{r} v{h - 2 * r:.1f} a{r},{r} 0 0 1 {-r},{r} "
            f"h{-(w - r):.1f} z")


def nice_max(v: float) -> float:
    for step in (1, 2, 5, 10, 20, 50):
        if v <= step * 6:
            return step * (int(v / step) + 1), step
    return v, v / 5


def svg_hbars(rows: list[tuple[str, float, str, str]], unit: str = "s") -> str:
    """rows: (label, value, css var of the fill, tooltip). Thin bars, recessive grid, a value label on every bar."""
    label_w, plot_w, row_h, bar_h, top = 230, 520, 24, 14, 22
    hi, step = nice_max(max((v for _, v, _, _ in rows), default=1))
    sx = lambda v: label_w + v / hi * plot_w  # noqa: E731
    height = top + row_h * len(rows) + 8
    out = [f'<svg viewBox="0 0 {label_w + plot_w + 70} {height}" role="img" class="chart">']
    t = 0.0
    while t <= hi + 1e-9:
        x = sx(t)
        out.append(f'<line x1="{x:.1f}" y1="{top - 6}" x2="{x:.1f}" y2="{height - 8}" class="grid"/>'
                   f'<text x="{x:.1f}" y="{top - 10}" class="tick" text-anchor="middle">{t:g} {unit}</text>')
        t += step
    out.append(f'<line x1="{label_w}" y1="{top - 6}" x2="{label_w}" y2="{height - 8}" class="axis"/>')
    for i, (label, v, fill, tip) in enumerate(rows):
        y = top + i * row_h
        w = max(v / hi * plot_w, 2)
        out.append(f'<g class="hit" data-tip="{html.escape(tip)}">'
                   f'<rect x="0" y="{y}" width="{label_w + plot_w + 70}" height="{row_h}" class="hitbox"/>'
                   f'<text x="{label_w - 8}" y="{y + row_h / 2 + 4}" class="label" text-anchor="end">'
                   f'{html.escape(label)}</text>'
                   f'<path d="{bar_path(label_w, y + (row_h - bar_h) / 2, w, bar_h)}" style="fill:var({fill})"/>'
                   f'<text x="{label_w + w + 6:.1f}" y="{y + row_h / 2 + 4}" class="value">{v:.1f} {unit}</text></g>')
    out.append("</svg>")
    return "".join(out)


OUTCOME_STYLE = {"published": ("--series-1", "Published"), "blocked": ("--series-2", "Blocked by a quality gate"),
                 "error": ("--series-3", "Stopped on an error")}


def write_html(path: Path, plan_: list[Scenario], f: dict) -> None:
    rows = []
    for sc in plan_:
        for j, r in enumerate(sorted(sc.records, key=lambda x: x["started_at"])):
            name = sc.name + (f" ({j + 1})" if len(sc.records) > 1 else "")
            fill, word = OUTCOME_STYLE[outcome(r)]
            stop = f" at {GATE_WORDS.get(r['failed_step'], r['failed_step'])}" if r["failed_step"] else ""
            rows.append((f"{sc.sid} {name}", r["duration_s"] or 0, fill,
                         f"{sc.sid} {name}: {word.lower()}{stop}, {r['duration_s']:.2f} s"))
    legend = "".join(f'<span class="key"><i style="background:var({c})"></i>{w}</span>'
                     for c, w in OUTCOME_STYLE.values())
    step_rows = [(k, v, "--series-1", f"{k}: median {v:.2f} s over {f['good_n']} good runs")
                 for k, v in sorted(f["steps"].items(), key=lambda kv: -kv[1])]

    def tile(big: str, small: str, sub: str = "") -> str:
        return f'<div class="tile"><b>{big}</b><span>{small}</span><em>{sub}</em></div>'

    t = f["tests"]
    tiles = [tile(f"{f['ok']} of {f['n']}", "scenarios behaved as expected"),
             tile(f"{f['bad_ok']} of {f['bad']}", "bad feeds stopped before the warehouse",
                  f"{f['bad_published']} published &middot; gate 1: {f['by_gate']['gate_files']}, gate 2: "
                  f"{f['by_gate']['gate_contract']}, gate 3: {f['by_gate']['gate_tables']}"),
             tile(f"{f['median']:.1f} s", "median good run",
                  f"{f['files']:,} files, {f['mb']:.1f} MB &middot; {f['fastest']:.1f}&ndash;{f['slowest']:.1f} s "
                  f"over {f['good_n']} runs"),
             tile(f"{f['blocked_median']:.1f} s", "median time to stop a bad feed", "fails fast, before transform"),
             tile(f"{f['peak_mb']:.0f} MB", "peak memory of one run",
                  ("Prefect client included; " if f["prefect"] else "")
                  + (f"this machine has {f['ram_gb']:.0f} GB" if f["ram_gb"] else ""))]
    if t:
        tiles.insert(2, tile(f"{sum(x['passed'] for x in t['tests'])} of {len(t['tests'])}", "automated tests pass",
                             f"{t['seconds']:.0f} s"))

    trs, group = [], None
    for sc in plan_:
        if sc.group != group:
            group = sc.group
            trs.append(f'<tr class="grp"><td colspan="6">{html.escape(group)}</td></tr>')
        mark = '<span class="ok">&#10003; yes</span>' if sc.ok else '<span class="no">&#10007; NO</span>'
        detail = html.escape(sc.result) + (f'<br><small>Changed: {html.escape(sc.what)}</small>' if sc.what else "")
        trs.append(f"<tr><td>{sc.sid}</td><td><b>{html.escape(sc.name)}</b><br><small>{html.escape(sc.fed)}</small>"
                   f"</td><td>{expected_words(sc)}</td><td>{detail}</td><td class=num>{sc.seconds:.1f}</td>"
                   f"<td>{mark}</td></tr>")
    test_rows = "".join(f"<tr><td><code>{x['name']}</code></td><td>{html.escape(x['words'])}</td><td>"
                        + ('<span class="ok">&#10003; pass</span>' if x["passed"] else '<span class="no">&#10007; FAIL'
                                                                                         '</span>') + "</td></tr>"
                        for x in (t["tests"] if t else []))
    where = ("Each run below also appears in the Prefect UI (Runs) under its scenario name."
             if f["prefect"] else "These runs were made without Prefect.")
    page = HTML.format(when=f["when"], tiles="".join(tiles), legend=legend, runs_chart=svg_hbars(rows),
                       steps_chart=svg_hbars(step_rows), good_n=f["good_n"], rows="".join(trs), where=where,
                       tests=(f'<h2>Automated tests</h2><table><tr><th>Test</th><th>What it checks</th><th>Result</th>'
                              f'</tr>{test_rows}</table>') if t else "",
                       limits="".join(f"<li>{html.escape(x)}</li>" for x in LIMITS))
    path.write_text(page)


HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Data pipeline: scenario report</title>
<style>
.viz-root {{ color-scheme: light; --page: #f9f9f9; --surface-1: #ffffff; --text-primary: #191919;
  --text-secondary: #666666; --grid: #e7e7e7; --axis: #c2c2c2; --border: rgba(11,11,11,0.10);
  --series-1: #257de0; --series-2: #f47230; --series-3: #00b894; --good: #006c10; --bad: #dc3c3d; }}
@media (prefers-color-scheme: dark) {{ :root:where(:not([data-theme="light"])) .viz-root {{ color-scheme: dark;
  --page: #0b0b0b; --surface-1: #191919; --text-primary: #efefef; --text-secondary: #9c9c9c; --grid: #303030;
  --axis: #474747; --border: rgba(255,255,255,0.10); --series-1: #338ced; --series-2: #e76624; --series-3: #00a888;
  --good: #53c556; --bad: #eb6263; }} }}
* {{ box-sizing: border-box; }}
body {{ margin: 0; }}
.viz-root {{ background: var(--page); color: var(--text-primary); font: 14px/1.45 system-ui, -apple-system,
  "Segoe UI", sans-serif; padding: 28px 32px 48px; min-height: 100vh; }}
main {{ max-width: 1120px; margin: 0 auto; }}
h1 {{ font-size: 24px; margin: 0 0 4px; }}
h2 {{ font-size: 17px; margin: 32px 0 4px; }}
.sub, .note {{ color: var(--text-secondary); margin: 0 0 12px; }}
.tiles {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin: 20px 0 8px; }}
.tile {{ background: var(--surface-1); border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; }}
.tile b {{ display: block; font-size: 28px; font-weight: 650; }}
.tile span {{ display: block; color: var(--text-primary); }}
.tile em {{ display: block; font-style: normal; color: var(--text-secondary); font-size: 12px; margin-top: 2px; }}
.card {{ background: var(--surface-1); border: 1px solid var(--border); border-radius: 10px; padding: 16px; }}
.legend {{ display: flex; gap: 18px; color: var(--text-secondary); margin: 0 0 8px; flex-wrap: wrap; }}
.key i {{ display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 6px; }}
.chart {{ width: 100%; height: auto; display: block; }}
.chart .grid {{ stroke: var(--grid); stroke-width: 1; }}
.chart .axis {{ stroke: var(--axis); stroke-width: 1; }}
.chart .tick {{ fill: var(--text-secondary); font-size: 11px; font-variant-numeric: tabular-nums; }}
.chart .label {{ fill: var(--text-primary); font-size: 12px; }}
.chart .value {{ fill: var(--text-secondary); font-size: 11px; font-variant-numeric: tabular-nums; }}
.chart .hitbox {{ fill: transparent; }}
.chart .hit:hover .hitbox {{ fill: var(--grid); opacity: .5; }}
table {{ width: 100%; border-collapse: collapse; background: var(--surface-1); border: 1px solid var(--border);
  border-radius: 10px; overflow: hidden; }}
th, td {{ text-align: left; vertical-align: top; padding: 8px 10px; border-top: 1px solid var(--grid); }}
th {{ color: var(--text-secondary); font-weight: 600; font-size: 12px; border-top: 0; }}
td small {{ color: var(--text-secondary); }}
td.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
th:nth-child(2) {{ width: 27%; }}
th:nth-child(3) {{ width: 12%; }}
tr.grp td {{ background: var(--page); font-weight: 650; padding-top: 12px; }}
.ok {{ color: var(--good); font-weight: 600; white-space: nowrap; }}
.no {{ color: var(--bad); font-weight: 700; white-space: nowrap; }}
code {{ font-size: 12px; }}
ul {{ padding-left: 20px; }}
#tip {{ position: fixed; pointer-events: none; background: var(--surface-1); color: var(--text-primary);
  border: 1px solid var(--border); border-radius: 8px; padding: 6px 10px; font-size: 12px; display: none;
  box-shadow: 0 4px 14px rgba(0,0,0,.12); max-width: 360px; }}
</style></head>
<body><div class="viz-root"><main>
<h1>Data pipeline: every scenario, one report</h1>
<p class="sub">Run {when}. Each row is a real pipeline run on the same output folder, in this order. {where}</p>
<div class="tiles">{tiles}</div>

<h2>How long each run took, and how it ended</h2>
<p class="note">Bad feeds are stopped early, before any table is written. Hover a bar for details.</p>
<div class="card"><div class="legend">{legend}</div>{runs_chart}</div>

<h2>Where the time goes in a good run</h2>
<p class="note">Median seconds per step over {good_n} good runs.</p>
<div class="card">{steps_chart}</div>

<h2>Every scenario</h2>
<table><tr><th>#</th><th>Scenario and what was fed</th><th>Expected</th><th>What happened</th><th>Seconds</th>
<th>As expected</th></tr>{rows}</table>
{tests}
<h2>What this does not prove</h2>
<ul>{limits}</ul>
</main><div id="tip"></div></div>
<script>
const tip = document.getElementById("tip");
document.querySelectorAll(".hit").forEach(g => {{
  g.addEventListener("mousemove", e => {{ tip.textContent = g.dataset.tip; tip.style.display = "block";
    tip.style.left = (e.clientX + 14) + "px"; tip.style.top = (e.clientY + 12) + "px"; }});
  g.addEventListener("mouseleave", () => {{ tip.style.display = "none"; }});
}});
</script>
</body></html>
"""


# ------------------------------------------------------------------ main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--quick", action="store_true", help="skip the automated tests; 2 good runs instead of 5")
    ap.add_argument("--no-prefect", action="store_true", help="run without Prefect even if its server is up")
    a = ap.parse_args()

    paths = default_paths()
    report_dir = paths.out / "scenarios"
    logs = report_dir / "logs"
    if logs.exists():
        shutil.rmtree(logs)
    logs.mkdir(parents=True)
    prefect = not a.no_prefect and prefect_up()
    plan_ = plan(2 if a.quick else 5)
    print(f"{len(plan_)} scenarios, " + ("through Prefect: watch them at http://127.0.0.1:4200/runs" if prefect else
                                          "without Prefect" + ("" if a.no_prefect else " (its server is not running)")))

    baseline: dict = {}
    for sc in plan_:
        before = fingerprint(paths)
        source = prepare(sc, paths)
        since = now()
        sc.labels = ([f"{sc.sid} {sc.name} ({i})" for i in (1, 2)] if sc.expect == "together"
                     else [f"{sc.sid} {sc.name}"])
        procs = [launch(lb, source, sc.env, prefect, logs / (sc.sid + (f"_{i}" if len(sc.labels) > 1 else "") + ".log"))
                 for i, lb in enumerate(sc.labels, 1)]
        wait(procs)
        sc.records = find_records(paths, since, sc.labels)
        judge(sc, paths, before, baseline)
        if source != DEFAULT_SOURCE and source.is_relative_to(paths.work):
            shutil.rmtree(source, ignore_errors=True)
        print(f"{sc.sid} {sc.name:26} {expected_words(sc):32} {sc.seconds:5.1f} s  "
              f"{'ok' if sc.ok else 'NOT AS EXPECTED: ' + sc.result}")

    peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss      # largest single run so far, before the tests
    peak_mb = peak / 1e6 if sys.platform == "darwin" else peak / 1e3      # bytes on macOS, KiB on Linux

    tests = None
    if not a.quick:
        print("Automated tests ...", end=" ", flush=True)
        tests = run_tests()
        print(f"{sum(x['passed'] for x in tests['tests'])} of {len(tests['tests'])} pass ({tests['seconds']:.0f} s)")
        if not tests["ok"]:
            print(tests["tail"])

    f = facts(plan_, tests, peak_mb, prefect)
    write_markdown(report_dir / "report.md", plan_, f)
    write_html(report_dir / "report.html", plan_, f)
    print(f"\n{f['ok']} of {f['n']} scenarios as expected; {f['bad_ok']} of {f['bad']} bad feeds stopped; "
          f"good run median {f['median']:.1f} s; peak memory {f['peak_mb']:.0f} MB")
    print(f"Report: {report_dir / 'report.html'}\n        {report_dir / 'report.md'}")
    all_ok = f["ok"] == f["n"] and (tests is None or tests["ok"])
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
