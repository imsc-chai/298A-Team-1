"""Monitoring: every run, step, quality check and alert is recorded in the warehouse (schema ops) and in
pipeline/out/runs.jsonl, and failures raise an alert.

Alerts always go to pipeline/out/alerts.log and ops.alerts. Optional channels:
  P17_ALERT_WEBHOOK=<url>   POST {"text": ...} to a Slack / Discord / Teams incoming webhook
  P17_DESKTOP_ALERTS=1      a macOS notification (useful in a live demo)

Status report:  pipeline/.venv/bin/python -m pipeline.monitor            (last 10 runs, slowest steps, failed checks)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone

import duckdb

from .config import Paths, default_paths

log = logging.getLogger("p17.pipeline")

OPS_DDL = [
    "CREATE SCHEMA IF NOT EXISTS ops",
    """CREATE TABLE IF NOT EXISTS ops.pipeline_runs (run_id VARCHAR, label VARCHAR, source VARCHAR, status VARCHAR,
       failed_step VARCHAR, error VARCHAR, started_at TIMESTAMPTZ, finished_at TIMESTAMPTZ, duration_s DOUBLE,
       files_ingested INTEGER, mb_ingested DOUBLE, row_counts VARCHAR, published_snapshot VARCHAR)""",
    """CREATE TABLE IF NOT EXISTS ops.step_runs (run_id VARCHAR, step VARCHAR, status VARCHAR, attempts INTEGER,
       started_at TIMESTAMPTZ, duration_s DOUBLE, detail VARCHAR)""",
    """CREATE TABLE IF NOT EXISTS ops.quality_checks (run_id VARCHAR, gate VARCHAR, check_name VARCHAR, severity VARCHAR,
       passed BOOLEAN, detail VARCHAR)""",
    "CREATE TABLE IF NOT EXISTS ops.alerts (run_id VARCHAR, raised_at TIMESTAMPTZ, level VARCHAR, message VARCHAR)",
]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


# ------------------------------------------------------------------ alerts
def alert(paths: Paths, run_id: str, level: str, message: str) -> dict:
    a = {"run_id": run_id, "raised_at": now(), "level": level, "message": message[:1000]}
    paths.alerts.parent.mkdir(parents=True, exist_ok=True)
    with paths.alerts.open("a") as f:
        f.write(f"{a['raised_at']}  {level.upper():7}  run {run_id}  {message}\n")
    (log.error if level == "error" else log.warning)("ALERT %s", message)
    hook = os.environ.get("P17_ALERT_WEBHOOK")
    if hook:
        try:
            req = urllib.request.Request(hook, data=json.dumps({"text": f"P17 pipeline {level}: {message}"}).encode(),
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=5).close()
        except Exception as e:                            # noqa: BLE001 - an alert channel must never break the run
            log.warning("webhook alert not delivered: %s", e)
    if os.environ.get("P17_DESKTOP_ALERTS") == "1" and sys.platform == "darwin":
        msg = message[:180].replace('"', "'").replace("\\", "/")
        subprocess.run(["osascript", "-e", f'display notification "{msg}" with title "P17 pipeline {level}"'],
                       check=False, capture_output=True)
    return a


# ------------------------------------------------------------------ run history
def record(paths: Paths, run) -> None:
    """Write the run to ops.* (retrying if another process holds the warehouse) and to runs.jsonl."""
    paths.out.mkdir(parents=True, exist_ok=True)
    with (paths.out / "runs.jsonl").open("a") as f:
        f.write(json.dumps(run.as_dict(), default=str) + "\n")
    for attempt in range(3):
        try:
            paths.warehouse.parent.mkdir(parents=True, exist_ok=True)
            con = duckdb.connect(str(paths.warehouse))
            try:
                for ddl in OPS_DDL:
                    con.execute(ddl)
                con.execute("BEGIN TRANSACTION")
                con.execute("INSERT INTO ops.pipeline_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
                    run.run_id, run.label, str(run.source), run.status, run.failed_step, run.error, run.started_at,
                    run.finished_at, run.duration_s, run.files, run.mb, json.dumps(run.row_counts), run.published])
                for s in run.steps:
                    con.execute("INSERT INTO ops.step_runs VALUES (?, ?, ?, ?, ?, ?, ?)",
                                [run.run_id, s["step"], s["status"], s["attempts"], s["started_at"], s["duration_s"],
                                 s.get("detail")])
                for c in run.checks:
                    con.execute("INSERT INTO ops.quality_checks VALUES (?, ?, ?, ?, ?, ?)",
                                [run.run_id, c.gate, c.name, c.severity, c.passed, c.detail])
                for a in run.alerts:
                    con.execute("INSERT INTO ops.alerts VALUES (?, ?, ?, ?)",
                                [a["run_id"], a["raised_at"], a["level"], a["message"]])
                con.execute("COMMIT")
            finally:
                con.close()
            return
        except duckdb.IOException as e:                   # warehouse locked by another process: wait and retry
            log.warning("warehouse busy (%s); retry %d of 3", e, attempt + 1)
            time.sleep(2)
    log.error("run %s kept in runs.jsonl only: the warehouse stayed locked", run.run_id)


def last_good_counts(paths: Paths) -> dict | None:
    if not paths.warehouse.is_file():
        return None
    try:
        con = duckdb.connect(str(paths.warehouse), read_only=True)
        try:
            row = con.execute("SELECT row_counts FROM ops.pipeline_runs WHERE status = 'success' "
                              "ORDER BY started_at DESC LIMIT 1").fetchone()
        finally:
            con.close()
    except duckdb.Error:
        return None
    return json.loads(row[0]) if row and row[0] else None


# ------------------------------------------------------------------ status report
def status(paths: Paths, n: int = 10) -> int:
    if not paths.warehouse.is_file():
        print("no runs yet: the warehouse does not exist (run: pipeline/.venv/bin/python -m pipeline.run)")
        return 1
    con = duckdb.connect(str(paths.warehouse), read_only=True)
    try:
        print(f"Warehouse {paths.warehouse}\n\nLast {n} runs")
        con.sql(f"""SELECT run_id, label, status, failed_step, round(duration_s, 1) AS seconds, files_ingested AS files,
                    strftime(started_at AT TIME ZONE 'America/Los_Angeles', '%m-%d %H:%M:%S') AS started_pt
                    FROM ops.pipeline_runs ORDER BY started_at DESC LIMIT {n}""").show(max_width=200)
        print("Steps of the latest run (slowest first: where the time goes)")
        con.sql("""SELECT step, status, attempts, round(duration_s, 2) AS seconds FROM ops.step_runs
                   WHERE run_id = (SELECT run_id FROM ops.pipeline_runs ORDER BY started_at DESC LIMIT 1)
                   ORDER BY duration_s DESC""").show(max_width=200)
        print("Quality checks that did not pass, latest 10")
        con.sql("""SELECT q.run_id, q.gate, q.check_name, q.severity, left(q.detail, 110) AS detail
                   FROM ops.quality_checks q JOIN ops.pipeline_runs r USING (run_id)
                   WHERE NOT q.passed ORDER BY r.started_at DESC LIMIT 10""").show(max_width=250)
        print("Success rate and run time by day")
        con.sql("""SELECT CAST(started_at AS DATE) AS day, count(*) AS runs,
                   count(*) FILTER (WHERE status = 'success') AS ok, round(median(duration_s), 1) AS median_s
                   FROM ops.pipeline_runs GROUP BY ALL ORDER BY day DESC LIMIT 7""").show()
    finally:
        con.close()
    serving = paths.serving
    print(f"Model A reads: {serving} -> {serving.resolve() if serving.is_symlink() else '(nothing published yet)'}")
    print(f"Alerts log:    {paths.alerts}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Pipeline run history and health")
    ap.add_argument("-n", type=int, default=10, help="how many runs to list")
    sys.exit(status(default_paths(), ap.parse_args().n))
