"""Step 5, load: copy the checked Parquet tables into the DuckDB warehouse in one transaction, then publish.

The warehouse (pipeline/out/warehouse/p17.duckdb) has five schemas:
  bronze      ingest_manifest: one row per file per run (what arrived, its hash, whether it changed)
  silver      the cleaned, typed tables
  gold        summaries for analysis and the benchmark tables
  restricted  answer-key metadata (task ids, categories, should-ask), kept apart from model-facing data
  ops         run history, step timings, quality-check results and alerts (written by monitor.py)

The load is all-or-nothing: if any table fails, the transaction rolls back and the warehouse keeps the last good data.
Publishing then swaps the checked Parquet into the lake and points lake/serving/current at the raw snapshot that
passed every gate. Model A can read that snapshot:  python -m demo.demo --dataset pipeline/out/lake/serving/current
"""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

import duckdb

from .config import Paths
from .ingest import MANIFEST
from .transform import GOLD_SQL, PARTITIONED, RESTRICTED, SILVER

log = logging.getLogger("p17.pipeline")

DESCRIPTIONS = {
    "silver.users": "one row per user: profile, time zone, user type, dev/val/test split, consent settings",
    "silver.contacts": "the people each user knows, with their relation",
    "silver.events": "calendar events with local and UTC times, duration, weekday, cancellation and attendees",
    "silver.emails": "emails split into new text, quoted reply, signature and footer; secrets masked; sender matched",
    "silver.email_recipients": "one row per recipient (to or cc) of each email, matched to contacts",
    "silver.files": "file metadata; photo size; text size only where consent allows reading",
    "silver.receipts": "receipt lines from receipts_nov.csv with typed dates and amounts",
    "silver.bills": "bills from bills_nov.csv with status split into paid / due and the due date",
    "silver.eval_runs": "one row per evaluation run from the run logs, with the scorer's reported numbers",
    "silver.task_results": "one row per task per evaluation run",
    "gold.daily_activity": "per user per day of November: events, cancellations, busy minutes, emails, spend",
    "gold.spend_by_category": "per user per receipt category: count, total, average",
    "gold.user_summary": "one row per user with the month's totals",
    "gold.archetype_summary": "the month's averages per user type",
    "gold.system_scores": "task success, leaks, asks and latency per evaluation run, recomputed from task rows",
    "gold.system_scores_by_category": "task success per evaluation run and task category",
    "restricted.tasks": "answer-key metadata per task (no answers); for evaluation only",
    "bronze.ingest_manifest": "every file of every run: size, SHA-256, records, parse status, change since last run",
}


def _parquet(staged: Path, layer: str, name: str) -> str:
    if layer == "silver" and name in PARTITIONED:
        return f"read_parquet('{staged / layer / name}/**/*.parquet', hive_partitioning = true)"
    return f"read_parquet('{staged / layer / name}.parquet', hive_partitioning = false)"


def load(paths: Paths, run_id: str, staged: Path) -> dict:
    paths.warehouse.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(paths.warehouse))
    counts = {}
    try:
        con.execute("BEGIN TRANSACTION")
        for s in ("bronze", "silver", "gold", "restricted", "ops"):
            con.execute(f"CREATE SCHEMA IF NOT EXISTS {s}")
        layers = [("silver", n, list(c)) for n, c in SILVER.items()] + [("gold", n, None) for n in GOLD_SQL] \
            + [("restricted", n, list(c)) for n, c in RESTRICTED.items()]
        for layer, name, cols in layers:
            select = ", ".join(cols) if cols else "*"
            con.execute(f"CREATE OR REPLACE TABLE {layer}.{name} AS SELECT {select} FROM {_parquet(staged, layer, name)}")
            counts[f"{layer}.{name}"] = con.execute(f"SELECT count(*) FROM {layer}.{name}").fetchone()[0]
        con.execute("""CREATE TABLE IF NOT EXISTS bronze.ingest_manifest (run_id VARCHAR, source VARCHAR, user_id VARCHAR,
                       rel_path VARCHAR, format VARCHAR, bytes BIGINT, sha256 VARCHAR, records INTEGER, parse_ok BOOLEAN,
                       parse_error VARCHAR, restricted BOOLEAN, change VARCHAR, ingested_at TIMESTAMPTZ)""")
        con.execute("DELETE FROM bronze.ingest_manifest WHERE run_id = ?", [run_id])
        con.execute(f"""INSERT INTO bronze.ingest_manifest SELECT * FROM read_json('{paths.bronze_run(run_id) / MANIFEST}',
                        format = 'newline_delimited', hive_partitioning = false, columns = {{'run_id': 'VARCHAR', 'source': 'VARCHAR',
                        'user_id': 'VARCHAR', 'rel_path': 'VARCHAR', 'format': 'VARCHAR', 'bytes': 'BIGINT',
                        'sha256': 'VARCHAR', 'records': 'INTEGER', 'parse_ok': 'BOOLEAN', 'parse_error': 'VARCHAR',
                        'restricted': 'BOOLEAN', 'change': 'VARCHAR', 'ingested_at': 'TIMESTAMPTZ'}})""")
        for table, text in DESCRIPTIONS.items():
            con.execute(f"COMMENT ON TABLE {table} IS '{text.replace(chr(39), chr(39) * 2)}'")
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    finally:
        con.close()
    log.info("load: %d tables written to %s in one transaction", len(counts), paths.warehouse)
    return counts


def publish(paths: Paths, run_id: str) -> str:
    """Swap the checked Parquet into the lake and point serving/current at this run's raw snapshot."""
    staged = paths.staged(run_id)
    for sub, dst in (("silver", paths.silver), ("gold", paths.gold), ("restricted", paths.restricted)):
        old = dst.with_name(dst.name + ".old")
        if old.exists():
            shutil.rmtree(old)
        if dst.exists():
            dst.rename(old)
        (staged / sub).rename(dst)
        if old.exists():
            shutil.rmtree(old)
    shutil.copy2(staged / "_transform_report.json", paths.lake / "_last_transform_report.json")
    shutil.rmtree(staged)

    snapshot = paths.bronze_run(run_id) / "dataset"
    (paths.bronze_run(run_id) / "_SUCCESS").write_text(run_id + "\n")
    paths.serving.parent.mkdir(parents=True, exist_ok=True)
    tmp = paths.serving.parent / ".current.tmp"
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    tmp.symlink_to(os.path.relpath(snapshot, paths.serving.parent))
    os.replace(tmp, paths.serving)                       # atomic: readers see the old or the new snapshot, never none
    log.info("publish: lake tables replaced; serving/current -> %s", snapshot)
    return str(snapshot)


def cleanup(paths: Paths, keep: int, current_run: str):
    """Keep the newest raw snapshots and the one being served; drop old staging folders."""
    served = paths.serving.resolve() if paths.serving.is_symlink() else None
    runs = sorted(paths.bronze.glob("run_id=*"))
    for d in runs[:-keep] if len(runs) > keep else []:
        if served and served.is_relative_to(d.resolve()):
            continue
        shutil.rmtree(d, ignore_errors=True)
    for d in paths.staging.glob("run_id=*") if paths.staging.is_dir() else []:
        if d.name != f"run_id={current_run}":
            shutil.rmtree(d, ignore_errors=True)

