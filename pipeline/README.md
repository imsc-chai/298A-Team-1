# Data pipeline: raw exports to a checked warehouse

The pipeline takes the 50 synthetic users' raw exports and the evaluation run logs. It lands them unchanged in a data
lake, checks them, cleans and reshapes them into tables, and loads those into a DuckDB warehouse. It runs every hour
under Prefect, which records every run, step, log line and retry. If any check fails, nothing is loaded or published,
and an alert is raised. Model A can read the last raw snapshot that passed every check.

```
 sources                      bronze (raw)            gate 1        gate 2          transform           gate 3        warehouse           publish
 dataset/users/*  ─┐          lake/bronze/            files         contract        clean, enrich,      tables        DuckDB              lake/silver, gold
  JSON, CSV,       ├─ ingest ─► run_id=<id>/ ────────► arrive  ─────► 74,163 ───────► aggregate ────────► 24 checks ───► bronze, silver, ───► serving/current ──► Model A
  text, PNG        │          + manifest              and parse     checks          → Parquet           (volumes,     gold, restricted,   (symlink)          (--dataset)
 */runs/* logs   ──┘          (hash, rows, change)                  (datagen/       (lake/_staging)     keys, privacy, ops
                                                                     validate.py)                        scores...)
           every run, step, check and alert → warehouse schema ops + Prefect UI + pipeline/out/alerts.log
```

Measured on 7 Dec 2026 on an 8 GB M1 MacBook Air: one full run takes about 4 s.

## Setup (once)

Use Python 3.13. The pipeline has its own environment because Prefect brings many dependencies.

```bash
python3.13 -m venv pipeline/.venv
pipeline/.venv/bin/pip install -r pipeline/requirements.txt
```

## Run it

All commands run from the repository root.

```bash
pipeline/.venv/bin/python -m pipeline.run                      # one run, no Prefect; exit code 0 = published
pipeline/.venv/bin/python -m pipeline.monitor                  # run history, slowest steps, failed checks
pipeline/.venv/bin/python -m pipeline.query --tables           # what is in the warehouse
pipeline/.venv/bin/python pipeline/tests/test_pipeline.py      # 7 tests, about 20 s
```

With the schedule and the monitoring UI, use three terminal tabs:

```bash
PREFECT_SERVER_ANALYTICS_ENABLED=false pipeline/.venv/bin/prefect server start    # tab 1: UI at http://127.0.0.1:4200
pipeline/.venv/bin/python -m pipeline.flow --serve                                 # tab 2: hourly schedule; waits for runs
pipeline/.venv/bin/python -m pipeline.flow --once --label demo                     # tab 3: one run now, shown in the UI
```

In the UI:

- **Deployments → p17-hourly** shows the schedule and the next runs.
- **Run → Custom run** starts a run on another `source`, such as a corrupted copy.
- **Runs → a run** shows each step as a task, with its state, duration, retries and log lines.

Everything the pipeline writes goes under `pipeline/out/`, which git ignores.

| Path | What it holds |
|---|---|
| `lake/bronze/run_id=<id>/` | raw files exactly as they arrived, plus `_manifest.jsonl`; the newest 3 runs are kept |
| `lake/silver/`, `lake/gold/`, `lake/restricted/` | Parquet from the last good run; big silver tables partitioned by user type |
| `lake/serving/current` | symlink to the last raw snapshot that passed every gate |
| `warehouse/p17.duckdb` | the warehouse |
| `alerts.log`, `runs.jsonl` | alerts and the run history as plain files |

## What each step does

**Ingest.** The pipeline reads two sources:

- Each user's exports: calendar, email and contacts as JSON, bills and receipts as CSV, notes and statements as text, and two photos as PNG.
- The evaluation run logs: `meta.json` and `scores.json` from each run folder in `model_a/runs/` and `baseline_reproduction/runs/`.

It writes 1,185 files (21.2 MB) per run. The manifest records each file's size, SHA-256, record count, whether it parses, and whether it is new, changed or unchanged since the last run.

**Gate 1, files.** Every file parses, every user arrived, and every file listed in a user's `index.json` is present.

**Gate 2, contract.** The team's own validator, `datagen/validate.py`, runs unchanged on the raw snapshot: 74,163 checks.

**Transform.** Cleaning counts from the 7 Dec run, all reported even when they are 0:

| What | Count |
|---|---|
| emails split into new text, quoted reply, signature and footer | 1,798 quoted replies, 3,273 signatures, 1,577 newsletter footers |
| "Re:" removed from subjects | 1,798 |
| registered secrets masked as `[REDACTED:Sxx]` in email text | 50 |
| health files not read (the user's consent denies it) | 100 |
| local timestamps also stored in UTC (each user's time zone) | 16,500 |
| senders matched to a contact | 4,673 |
| bills with status split into `paid` or `due` + due date | 200 |
| events with no location (kept as NULL, no imputation) | 882 |
| exact duplicates dropped, rows rejected, file sizes not matching the index | 0, 0, 0 |

**Gate 3, tables.** 24 checks on the cleaned tables:

- row counts against the manifest's targets
- unique keys
- required values present
- time window
- replies and attendees that resolve to real emails and contacts
- no secret left after masking
- denied files never read
- benchmark scores recomputed from the logs equal to the scorer's own numbers (success, leaks, 95th-percentile latency) for all 12 runs
- a drift warning if row counts move more than 10% from the last good run

**Load.** Everything is written to DuckDB in one transaction, so a failed load rolls back and the warehouse keeps the last good data. Retried twice if another process holds the warehouse. Runs never overlap: a run started while another is going waits for it to finish.

**Publish.** The checked Parquet replaces the lake tables, and `serving/current` moves to this run's snapshot.

| Schema | Tables |
|---|---|
| `bronze` | `ingest_manifest` (every file of every run) |
| `silver` | `users` 50, `contacts` 750, `events` 4,500, `emails` 7,500, `email_recipients` 8,200, `files` 600, `receipts` 1,260, `bills` 200, `eval_runs` 12, `task_results` 2,400 |
| `gold` | `daily_activity` 1,500, `spend_by_category` 293, `user_summary` 50, `archetype_summary` 5, `system_scores` 12, `system_scores_by_category` 60 |
| `restricted` | `tasks` 500 (answer-key metadata, no answers) |
| `ops` | `pipeline_runs`, `step_runs`, `quality_checks`, `alerts` |

## Live demo (5 minutes)

| Minute | Show | Command or place | Rubric item |
|---|---|---|---|
| 0:00 | The audience picks a user. Open their raw folder: JSON, CSV, text, PNG | `ls -R dataset/users/user_XX/data` | Ingestion |
| 0:20 | Start a run in the UI (Deployments → p17-hourly → Run). Show the schedule, the steps and the retry setting while it runs | Prefect UI | Monitoring |
| 1:20 | The ingest manifest of that run: formats, hashes, changes since last run | `python -m pipeline.query "SELECT format, count(*), sum(bytes) FROM bronze.ingest_manifest WHERE run_id = (SELECT max(run_id) FROM bronze.ingest_manifest) GROUP BY ALL"` | Ingestion |
| 1:40 | One email before and after cleaning, then the cleaning counts | `python -m pipeline.query --before-after` | Transformation |
| 2:20 | Warehouse tables with descriptions, then an audience question | `python -m pipeline.query --tables` and `--demo` | Warehouse |
| 3:20 | Corrupt the audience's user, run, watch the gate fail red and the alert | `python -m pipeline.corrupt --user user_XX --kind secret`, then Custom run with that `source` | Monitoring, data quality |
| 4:20 | Run history and slowest steps; Model A still reads the last good snapshot | `python -m pipeline.monitor` | Monitoring |

Corruption types (`--list`):

- `secret`: a registered secret pasted into an email. Caught by gate 2.
- `duplicate-id`: two events share an id. Gate 2.
- `bad-time`: an event ends before it starts. Gate 2.
- `missing-file`: the receipts CSV is gone. Gate 1.
- `broken-json`: a truncated calendar export. Gate 1.
- `drop-user`: a whole user missing. Gate 1.

All six were tested on 7 Dec: each stopped the run, and the published snapshot stayed the same.

To show a retry live: `P17_INJECT_TRANSIENT=ingest pipeline/.venv/bin/python -m pipeline.flow --once --label retry-demo`. This injects one fake failure into ingest; Prefect shows the retry, then the run completes. Say out loud that the failure is injected.

For a pop-up alert during the demo, set `P17_DESKTOP_ALERTS=1` (macOS). For Slack, Discord or Teams, set `P17_ALERT_WEBHOOK=<incoming webhook URL>`.

## Model A on the pipeline's output

```bash
.venv/bin/python -m demo.demo --dataset pipeline/out/lake/serving/current --user user_26 --today "2026-11-17 09:00"
.venv/bin/python -m harness.run_eval --dataset pipeline/out/lake/serving/current --agent model_a --users user_26 --tasks T07 --run 1
```

## Limits (say these out loud)

- The warehouse is DuckDB on one laptop, not a cloud warehouse. The Prefect server is local too. Scheduled runs happen only while `--serve` is running.
- The sources are synthetic exports, read from folders. A real deployment would read calendar and mail APIs.
- Masking and the secret check know only the 8 registered secrets per user. A new, made-up card number pasted into an email is not caught.
- Photos are described by size only; their text is not extracted (that needs the local vision model).
- The answer key (`eval/`) passes through bronze because the validator needs it. Only its metadata reaches the warehouse, in `restricted`.
