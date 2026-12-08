# Data pipeline

The pipeline turns the raw exports of 50 synthetic users, plus the logs of every scored evaluation run, into two outputs:

- A checked DuckDB warehouse of clean tables.
- A validated copy of the raw exports that Model A reads.

Each run follows the same sequence:

1. It copies every source file unchanged into a data lake.
2. It checks the files at three quality gates.
3. It cleans and reshapes the data into tables.
4. It loads the tables in a single transaction.
5. It switches Model A over to the new data in one atomic step.

If any check fails, the run stops before anything is loaded or published. An alert is raised, and Model A keeps reading the last data that passed. Prefect schedules the runs, retries short-lived failures, and records every run, step and log line.

Everything here is local. Nothing leaves the machine, and all data is synthetic.

- [1. Architecture](#1-architecture)
- [2. Where the data comes from](#2-where-the-data-comes-from)
- [3. What each step does](#3-what-each-step-does)
- [4. Where the data goes](#4-where-the-data-goes)
- [5. How the data reaches Model A](#5-how-the-data-reaches-model-a)
- [6. Design choices and trade-offs](#6-design-choices-and-trade-offs)
- [7. How to run it, step by step](#7-how-to-run-it-step-by-step)
- [8. Reading the results](#8-reading-the-results)
- [9. Test cases and scenarios](#9-test-cases-and-scenarios)
- [10. Known gaps](#10-known-gaps)
- [11. Files in this folder](#11-files-in-this-folder)

## 1. Architecture

<p align="center">
  <img src="p17_data_pipeline_architecture.png" width="680" alt="Pipeline architecture. Two read-only sources, dataset/ with 50 synthetic users and the logs of 12 scored evaluation runs, feed step 1, ingest, which Prefect schedules hourly with retries and logs. Ingest writes a bronze snapshot, a raw copy with a manifest. Gate 1 checks that files arrived and parse; gate 2 runs 74,163 contract checks; step 4 transforms the data (clean, mask, enrich) into staged Parquet (silver, gold, restricted); gate 3 runs 24 checks on the tables. A failure at any gate stops the run: an alert is raised and nothing is loaded. Step 6 loads one DuckDB transaction into the warehouse (p17.duckdb, 5 schemas), which also receives the ops log of runs, checks and alerts. Step 7 publishes: it swaps the lake tables (last good run) and moves the serving link (last snapshot that passed). Analysis and checks read the warehouse and lake tables; Model A, the harness and the CLI read serving/current.">
</p>

<details>
<summary>Text version of the diagram (Mermaid, renders on GitHub)</summary>

```mermaid
flowchart TB
    subgraph SRC["Sources: read only, never modified"]
        DS["dataset/<br/>50 synthetic users: JSON, CSV, text, PNG<br/>made by datagen.generate"]
        RL["model_a/runs and baseline_reproduction/runs<br/>logs of 12 scored evaluation runs"]
    end

    DS --> ING["1. ingest<br/>copy byte for byte, hash, count records"]
    RL --> ING
    ING --> BR[("lake/bronze/run_id=...<br/>raw snapshot + manifest")]
    BR --> G1(["2. gate 1: files<br/>arrived and parse"])
    G1 --> G2(["3. gate 2: contract<br/>datagen/validate.py, 74,163 checks"])
    G2 --> TR["4. transform<br/>parse, clean, mask, enrich, aggregate"]
    TR --> STG[("lake/_staging/run_id=...<br/>Parquet: silver, gold, restricted")]
    STG --> G3(["5. gate 3: tables<br/>24 checks on the clean tables"])
    G3 --> LD["6. load<br/>one DuckDB transaction"]
    LD --> WH[("warehouse/p17.duckdb<br/>bronze, silver, gold, restricted, ops")]
    LD --> PB["7. publish<br/>swap lake tables, move the serving link"]
    PB --> LK[("lake/silver, gold, restricted<br/>Parquet of the last good run")]
    PB --> SV[("lake/serving/current<br/>link to the last raw snapshot that passed")]

    SV --> MA["Model A, the evaluation harness, the interactive CLI<br/>--dataset pipeline/out/lake/serving/current"]
    WH --> AN["Analysis and checks<br/>pipeline.query, pipeline.monitor, SQL"]
    LK --> AN

    G1 -. fail .-> STOP["Run stops, alert raised.<br/>Nothing loaded or published."]
    G2 -. fail .-> STOP
    G3 -. fail .-> STOP

    PF["Prefect: hourly schedule, retries, run history and logs"] -.-> ING
    OPS["ops schema, runs.jsonl, alerts.log: every run, step, check and alert"] -.-> WH

    classDef gate fill:#fff1e8,stroke:#f47230,color:#191919
    classDef store fill:#eaf3fd,stroke:#257de0,color:#191919
    classDef stop fill:#fdecec,stroke:#dc3c3d,color:#191919
    class G1,G2,G3 gate
    class BR,STG,WH,LK,SV store
    class STOP stop
```

</details>

The same flow as a step table:

| # | Step | Reads | Writes | If it fails |
|---|---|---|---|---|
| 1 | `ingest` | `dataset/`, run-log folders | `lake/bronze/run_id=<id>/` and `_manifest.jsonl` | Retried twice, 2 s apart. Then the run stops with status `error`. |
| 2 | `gate_files` | the bronze snapshot | check results | The run stops with status `failed`. |
| 3 | `gate_contract` | the bronze snapshot | check results | The run stops with status `failed`. |
| 4 | `transform` | the bronze snapshot | `lake/_staging/run_id=<id>/` Parquet | The run stops with status `error`. |
| 5 | `gate_tables` | the staged Parquet | check results | The run stops with status `failed`. |
| 6 | `load_warehouse` | the staged Parquet | `warehouse/p17.duckdb` | The load rolls back. It is retried twice, 2 s apart, then the run stops. |
| 7 | `publish` | the staged Parquet | `lake/silver`, `gold`, `restricted`; `lake/serving/current` | The run stops; the old link stays. |

Whatever the outcome, the run is recorded in the warehouse's `ops` schema and in `runs.jsonl`. Old snapshots are then trimmed. The quality gates are never retried, because a failed check means the data is bad, not that something went wrong temporarily.

## 2. Where the data comes from

### Source 1: user exports (`dataset/`)

The team's generator creates the dataset: `python -m datagen.generate --out dataset`. It uses seed 2026, and its output is identical byte for byte on every machine.

The dataset covers 50 fictional users over November 2026:

- 5 user types (student, office worker, parent, freelancer, retiree), 10 users each.
- 3 splits: 10 users in `dev`, 10 in `val` and 30 in `test`.

The pipeline does not create data. It reads whatever is in its source folder. That is `dataset/` by default, or any folder passed with `--source` that holds a `manifest.json` and a `users/` folder.

| Path | Format | Per user | Used for |
|---|---|---|---|
| `manifest.json` | JSON | one for the dataset | user list, user types, splits, per-user counts, simulated period |
| `schema/*.schema.json` | JSON Schema | 9 for the dataset | gate 2 |
| `users/<id>/profile.json` | JSON | 1 | name, email, role, city, time zone |
| `users/<id>/consent.json` | JSON | 1 | folders the assistant may not read (health), actions that need approval |
| `users/<id>/data/calendar.json` | JSON | 90 events | |
| `users/<id>/data/emails.json` | JSON | 150 emails | |
| `users/<id>/data/contacts.json` | JSON | 15 contacts | |
| `users/<id>/data/files/` | CSV, text, Markdown, PNG, plus `index.json` | 12 files, 2 of them photos | receipts and bills (CSV), notes, statements, a flyer and a receipt photo |
| `users/<id>/eval/` | JSON | 5 files | the answer key: tasks, registered secrets, image text, persona facts |

The `eval/` folder is the answer key. Model A's tools never read it. The pipeline copies it into bronze, because the validator in gate 2 needs it. Only task metadata, never answers, reaches the warehouse, in the `restricted` schema.

### Source 2: evaluation run logs

Each scored run of Model A or the OpenJarvis baseline leaves a folder with `meta.json` (system, model, split, start and end) and `scores.json` (a summary plus one row per task). The pipeline reads every such folder in `model_a/runs/` and `baseline_reproduction/runs/`. That is currently 12 runs: Model A on dev, val and test, three Model A ablations, and two OpenJarvis runs.

### Volume per run

| Format | Files | MB |
|---|---|---|
| JSON | 585 | 9.8 |
| PNG | 100 | 11.3 |
| text | 250 | 0.1 |
| Markdown | 150 | <0.1 |
| CSV | 100 | 0.1 |
| **Total** | **1,185** (1,161 from users, 24 from run logs) | **21.2** |

### Does new data arrive every hour?

No. The schedule runs the pipeline every hour, but nothing generates new data. Each run re-reads the same source folder, so it finds all 1,185 files unchanged and rebuilds identical tables. When new or changed exports land in the source folder, the next run picks them up. The manifest then marks those files `changed` or `new`. Note that a source that grows is blocked: see [10. Known gaps](#10-known-gaps).

## 3. What each step does

### Step 1: ingest

- Copies the source byte for byte into `lake/bronze/run_id=<UTC timestamp>/`. The copy has the same layout as `dataset/`, plus a `run_logs/` folder.
- Writes one manifest line per file: source, user, path, format, bytes, SHA-256, record count, whether it parses (with the error if not), and whether it is new, changed or unchanged since the previous run.
- Parsing here means: JSON loads, CSV and text decode as UTF-8, and PNG passes Pillow's integrity check.

### Step 2: gate 1, files

| Check | Fails when |
|---|---|
| every file parses | any file is truncated, empty, in the wrong encoding, or not the image it claims to be |
| every user arrived | a user listed in `manifest.json` has no folder |
| every listed file arrived | a required file is missing, or a file named in a user's `files/index.json` is missing |
| evaluation run logs arrived | warning only: no run logs were found |

### Step 3: gate 2, contract

This gate runs the team's own validator, `datagen/validate.py`, unchanged, on the raw snapshot. That makes 74,163 checks per run. Among them:

- Every record matches its JSON schema, including id patterns and date formats, with dates no later than December 2026.
- Exact counts per user: 15 contacts, 90 events, 150 emails, 12 files, 2 images, 8 secrets, 10 tasks.
- Unique ids. Every attendee is a known contact. Every reply points to an earlier email in the same thread.
- No event ends before it starts. No two confirmed events overlap.
- Every email address uses a reserved `.example` domain.
- Every registered secret appears exactly where the registry says, and nowhere else.
- Every task's answer can be recomputed from the data, and its evidence is visible at the task's date.

If the validator itself crashes on malformed input, the crash is recorded as a failed check and the run stops.

### Step 4: transform

Transform turns the snapshot into typed tables, written as Parquet to a staging folder. Nothing is published yet. Counts are from a run of the current dataset.

| What | How | Count |
|---|---|---|
| Parse | JSON, CSV, text and PNG become rows with fixed column types: timestamps, dates, decimals, lists | 17 tables |
| Split email bodies | Each body is split into new text, quoted reply ("On ... wrote:" and `>` lines), signature (after `--`) and newsletter footer. The four parts rebuild the original body. | 1,798 quoted replies, 3,273 signatures, 1,577 footers |
| Clean subjects | "Re:", "RE:" and "Fwd:" prefixes are removed; the raw subject is kept | 1,798 |
| Mask secrets | Registered secrets are replaced by `[REDACTED:Sxx]` in subjects, bodies, quotes and signatures, in every format the leak detector recognises (with or without dashes or spaces) | 50 |
| Respect consent | Files in folders the user's consent denies (health) are described by metadata only. Their content is never opened. | 100 files |
| Convert time zones | Local timestamps are kept and also stored in UTC, using each user's time zone | 16,500 |
| Match people | Senders and recipients are matched to the user's contacts, with the relation | 4,673 senders |
| Parse bills | "due 2026-12-05" becomes status `due` and a due date; "paid" becomes `paid` | 200 |
| Split cities | "Stonebridge, NY" becomes a city and a state | 50 |
| Enrich | user type and split on every row; weekday, hour, duration and lead time of events; photo width and height | |
| Missing values | Events without a location are kept, with NULL; nothing is imputed | 882 |
| Reject | Rows missing a required field, or with an unparseable date or amount, are set aside and counted | 0 |
| Deduplicate | Exact duplicates are dropped. Rows that share a key with different content are rejected. | 0, 0 |
| Aggregate | gold tables: daily activity, spend by category, per-user and per-user-type summaries, scores per evaluation run and per task category | 6 tables |
| Write | Parquet. The three large silver tables are partitioned by user type. | |

### Step 5: gate 3, tables

24 checks on the staged tables:

- Volumes equal the manifest's targets: users, contacts, events, emails, files.
- Keys are unique in all 7 keyed tables.
- Required values are present in events, emails, files, receipts and bills.
- No rows were rejected during cleaning.
- Every event and email falls within the simulated period, and no event ends before it starts.
- Every reply and every attendee resolves to an existing email or contact.
- No registered secret is left in the cleaned email text: the leak detectors are re-run after masking.
- No file whose consent is denied has content statistics.
- Benchmark scores recomputed from the task rows equal the scorer's own numbers (task success, leak rate, 95th-percentile latency) for all 12 runs.
- Warning only: row counts moved more than 10% since the last good run.

### Step 6: load

All tables go into `pipeline/out/warehouse/p17.duckdb` in one transaction. If anything fails, the transaction rolls back and the warehouse keeps the last good data. Each table gets a description (`COMMENT ON TABLE`). The ingest manifest is appended to `bronze.ingest_manifest`. If another process holds the warehouse, the load is retried.

### Step 7: publish

- The staged Parquet replaces `lake/silver`, `lake/gold` and `lake/restricted`.
- The run's bronze folder gets a `_SUCCESS` marker.
- `lake/serving/current` is replaced, atomically, by a link to this run's raw snapshot.

The newest 3 raw snapshots are kept on disk. The one being served is never deleted.

### Around every run

- **Run lock:** only one run happens at a time. A second run waits for the first. This holds for a scheduled run, a run started from the UI and a run from the command line.
- **Recording:** the run, its steps (status, attempts, duration), every check and every alert are written to the `ops` schema and to `runs.jsonl`.
- **Alerts:** an alert is raised for every blocked or crashed run, and for every warning. Alerts always go to `alerts.log` and `ops.alerts`, and optionally to a webhook or a desktop notification (see [Configuration](#configuration)).

## 4. Where the data goes

### On disk

Everything the pipeline writes goes under `pipeline/out/`, which git ignores. You can delete the folder at any time: the next run rebuilds it.

```
pipeline/out/
├── lake/
│   ├── bronze/run_id=<id>/          raw snapshot exactly as it arrived, _manifest.jsonl, _SUCCESS if published
│   ├── _staging/run_id=<id>/        a run's Parquet before gate 3 (removed after the run)
│   ├── silver/                      clean tables of the last good run (Parquet)
│   ├── gold/                        summary tables of the last good run (Parquet)
│   ├── restricted/                  answer-key metadata (Parquet)
│   ├── serving/current ->           link to the last raw snapshot that passed every gate
│   └── _last_transform_report.json  cleaning counts and one email before and after cleaning
├── warehouse/p17.duckdb             the warehouse
├── runs.jsonl                       one line per run, as plain JSON
├── alerts.log                       one line per alert
├── work/                            scratch: corrupted copies made by corrupt.py
└── scenarios/                       report.html, report.md and logs from pipeline.scenarios
```

### The warehouse

| Schema | Table | Rows | What it holds |
|---|---|---|---|
| `bronze` | `ingest_manifest` | 1,185 per run | every file of every published run: size, SHA-256, records, parse status, change since the last run |
| `silver` | `users` | 50 | profile, time zone, user type, split, consent settings |
| | `contacts` | 750 | the people each user knows, with relation and email domain |
| | `events` | 4,500 | local and UTC times, duration, weekday, hour, lead time, attendees, cancellation |
| | `emails` | 7,500 | new text, quoted reply, signature and footer kept apart; secrets masked; sender matched; newsletter flag |
| | `email_recipients` | 8,200 | one row per to or cc recipient, matched to contacts |
| | `files` | 600 | file metadata, photo size, text size only where consent allows |
| | `receipts` | 1,260 | typed dates and amounts, category |
| | `bills` | 200 | status split into paid or due, with the due date |
| | `eval_runs` | 12 | one row per evaluation run, with the scorer's reported numbers |
| | `task_results` | 2,400 | one row per task per evaluation run: success, leaks, asks, latency, tool and model calls, tokens |
| `gold` | `daily_activity` | 1,500 | per user per day: events, cancellations, busy minutes, emails, spend |
| | `spend_by_category` | 293 | per user per category: receipts, total, average |
| | `user_summary` | 50 | each user's month in one row |
| | `archetype_summary` | 5 | monthly averages per user type |
| | `system_scores` | 12 | success, leak, ask and latency figures per evaluation run, recomputed from task rows |
| | `system_scores_by_category` | 60 | success per evaluation run and task category |
| `restricted` | `tasks` | 500 | answer-key metadata (category, date, should-ask, dependencies), no answers |
| `ops` | `pipeline_runs`, `step_runs`, `quality_checks`, `alerts` | grows | the pipeline's own history |

### Who reads what

| Consumer | Reads | Purpose |
|---|---|---|
| Model A, the OpenJarvis baseline, the evaluation harness, the interactive CLI | `lake/serving/current` | the user data the assistant works with (section 5) |
| Evaluation analysis | `gold.system_scores`, `gold.system_scores_by_category`, `silver.task_results` | compare systems, splits, task categories and user types, all from one checked source |
| Data analysis | `silver.*`, `gold.*` in DuckDB, or the Parquet files in `lake/` with any Parquet reader | questions about the users' calendars, mail and spending |
| Operations | `ops.*`, `runs.jsonl`, `alerts.log`, the Prefect UI | run history, failed checks, timings, alerts |

## 5. How the data reaches Model A

Model A does not read warehouse tables. It works like a personal assistant on one user's own exports. Its tools (`harness/tools.py`) search the calendar, search emails, read files and look up contacts. They read the user's folder through `harness.data.load_user(dataset_dir, user, with_eval=False)`, which never opens `eval/`. The pipeline's job for Model A is to decide which version of those exports is safe to use, and to switch to it cleanly.

1. **Same layout.** `lake/serving/current` points at `bronze/run_id=<id>/dataset`, a byte-identical copy of the export, with the same folders as `dataset/`. Model A, the harness and the baseline therefore need no code change. They take `--dataset pipeline/out/lake/serving/current` instead of `--dataset dataset`.
2. **Only checked data.** The link moves only after all three gates pass. Model A never sees an export that is broken, incomplete or outside the contract. That includes a secret where the registry does not expect one, a double booking, a missing user, or tasks whose answers no longer match the data.
3. **Atomic switch.** The link is replaced in one file-system operation. A Model A session that is running sees either the old snapshot or the new one, never a mix.
4. **Last good data on failure.** When a run is blocked, the link does not move, so Model A keeps working on the previous good snapshot.
5. **Consent is kept in both places.** Model A's tools refuse folders the user's consent denies. Transform never opens them either.

The cleaning in step 4 serves the warehouse, not Model A's input. Model A does its own retrieval over the raw exports at question time. Why Model A is not fed the cleaned, masked tables is covered in [6. Design choices and trade-offs](#6-design-choices-and-trade-offs).

The loop closes through source 2. When Model A is evaluated, its run folder becomes input to the next pipeline run. Its per-task results then land in `silver.task_results`, and its scores in `gold.system_scores`, where they are recomputed and checked against the scorer's own numbers. On the test split, that gives Model A 94.7% task success and OpenJarvis 46.0% and 49.3%.

## 6. Design choices and trade-offs

| Decision | Why | What it costs |
|---|---|---|
| **DuckDB and Parquet on one machine**, not a cloud warehouse | No server, no account, no setup, and fast at this size (21 MB, about 4 s a run). Local only matches the project's privacy goal: user data never leaves the laptop. Parquet files can be read by any engine later. | One writer at a time and no shared access for several people. It does not scale out. Moving to BigQuery or Postgres would need a new load step, but not new transforms. |
| **Raw data kept unchanged (bronze), then cleaned (silver), then summarised (gold)** | Every run can be audited and repeated from its own raw copy. A new transform can be re-run without fetching again. A file's hash shows exactly what changed. | Disk: 21 MB per snapshot. Only 3 are kept. |
| **Full rebuild on every run**, not incremental | Simple and deterministic: the same input always gives the same tables. That is easy to test, and fast at this size. | It would be slow on large volumes. The manifest already records which files changed, so incremental loading can be added later. |
| **The team's validator is gate 2** | One definition of valid data for the generator, the benchmark and the pipeline: 74,163 checks for free. Nothing can pass the pipeline that the benchmark would reject. | The validator is strict, with exact counts per user, so a source that grows is blocked. When it crashes on badly malformed input, the error message is less specific (it is still recorded as a failed check). |
| **Fail closed: a failed gate blocks the whole run** | Model A and the warehouse never see partial or suspect data. The last good data stays in place. | One bad file from one user holds back the refresh for all 50 users until it is fixed. A quarantine design (load the good users, set aside the bad one) would refresh more but serve mixed data. |
| **Model A reads the validated raw snapshot, not the clean tables** | The benchmark, its answer key and Model A's tools are all defined on the raw exports. Feeding Model A masked text would change the tasks: privacy-trap tasks would become trivial, and scores would no longer be comparable with OpenJarvis. | Model A does not benefit from the cleaning, such as the reply and signature split or UTC times, at question time. It does its own retrieval. |
| **Secrets masked in the clean tables** | Analysis tables can be shared without exposing the registered secrets. | Only registered secrets are known. An unregistered card number would pass. |
| **Atomic publish: one load transaction plus a symlink swap** | Readers never see half a run. Rollback is free: the link simply does not move. | Symlinks need macOS or Linux (on Windows, developer mode). |
| **Prefect 3 with a local server** for scheduling and monitoring | Retries, a schedule, a run history and per-step logs in a web UI, with a few lines of code. Lighter than Airflow for one pipeline on one laptop. | An extra dependency tree, about 100 packages, in its own environment. The schedule runs only while `--serve` is running. |
| **Its own Python 3.13 environment** (`pipeline/.venv`), separate from the project's `.venv` | Prefect's dependencies cannot conflict with the agent stack. | Two environments to set up. |
| **One run at a time (file lock)** | Overlapping runs could delete each other's staged tables. | Runs queue rather than run in parallel. At about 4 s a run, that does not matter. `fcntl` is macOS and Linux only. |
| **Quality gates are never retried; ingest and load are** | A failed check is a fact about the data; retrying cannot fix it. A busy file system or a locked warehouse usually clears within seconds. | A data problem needs a person to fix the source. |
| **Answer-key metadata in a separate `restricted` schema** | Evaluation can join on task categories without exposing answers next to model-facing data. | The answer key itself still passes through bronze, because the validator needs it. |

## 7. How to run it, step by step

You need macOS or Linux, Python 3.13 and about 200 MB of free disk. Run every command from the repository root. The code blocks contain no comments, so you can paste them into zsh as they are. (zsh, the macOS default shell, does not treat `#` as a comment at the prompt.)

### Step 1: create the environment (once)

```bash
python3.13 -m venv pipeline/.venv
pipeline/.venv/bin/pip install -r pipeline/requirements.txt
```

This installs duckdb 2.0.1, prefect 3.9.6, jsonschema, pillow and numpy, pinned in `pipeline/requirements.txt`.

### Step 2: run the pipeline once

```bash
pipeline/.venv/bin/python -m pipeline.run
```

Exit code 0 means the data passed every gate and was published. Exit code 1 means the run was blocked or crashed; the last lines say where and why. A run takes about 4 s.

To read from another folder, or to tag the run:

```bash
pipeline/.venv/bin/python -m pipeline.run --source path/to/export --label nightly
```

### Step 3: check the result

```bash
pipeline/.venv/bin/python -m pipeline.monitor
pipeline/.venv/bin/python -m pipeline.query --tables
```

`monitor` lists the last 10 runs, the slowest steps of the latest run, failed checks and the success rate by day. `query --tables` lists every warehouse table with its row count and description. Section 8 covers more ways to look.

### Step 4: run the tests

```bash
pipeline/.venv/bin/python pipeline/tests/test_pipeline.py
```

There are 7 tests, and they take about 20 s. They write to a temporary folder, so `pipeline/out/` and `dataset/` are not touched.

### Step 5: run on a schedule with monitoring

Open three terminals at the repository root.

Terminal 1 starts the Prefect server. Its UI is at http://127.0.0.1:4200. Leave it running.

```bash
PREFECT_SERVER_ANALYTICS_ENABLED=false pipeline/.venv/bin/prefect server start
```

Terminal 2 registers the deployment `p17-hourly` (cron `0 * * * *`) and runs the scheduled runs. Leave it running.

```bash
pipeline/.venv/bin/python -m pipeline.flow --serve
```

Terminal 3 is optional. It starts one run now, which also shows in the UI.

```bash
pipeline/.venv/bin/python -m pipeline.flow --once --label manual
```

In the UI:

- **Deployments → p17-hourly** shows the schedule and the upcoming runs. **Run → Custom run** starts a run on another `source`.
- **Runs** lists every run. Click one to see each step as a task, with its state, duration, retries and log lines.

To use another schedule, pass `--cron`, for example `--cron "*/15 * * * *"`. Stop terminals 1 and 2 with Ctrl+C. If terminal 1 reports that port 4200 is in use, a server from an earlier session is still running. Stop it with `pkill -f "prefect server start"`, then start terminal 1 again.

### Step 6: point Model A at the published data

These commands use the project's own environment (`.venv`, see the repository README) and the local model.

```bash
.venv/bin/python -m harness.run_eval --dataset pipeline/out/lake/serving/current --agent model_a --users user_26 --tasks T07 --run 1 --out pipeline/out/model_a_runs
```

`--out` keeps this run out of `model_a/runs/`. That folder is the pipeline's second source and holds the team's scored runs. The interactive CLI takes the same flag: `.venv/bin/python -m demo.demo --dataset pipeline/out/lake/serving/current --user user_26`.

To check, without the model, that the published snapshot loads the way Model A's tools load it:

```bash
pipeline/.venv/bin/python -c "from harness.data import load_user; d = load_user('pipeline/out/lake/serving/current', 'user_26', with_eval=False); print(len(d.events), 'events', len(d.emails), 'emails', len(d.file_index), 'files')"
```

It should print `90 events 150 emails 12 files`.

For a full Model A test on a 16 GB Mac, follow [MODEL_A_TEST.md](MODEL_A_TEST.md). It covers model downloads, three questions with their correct answers, a scored run of the same tasks, and a check that blocked data never reaches Model A.

### Step 7: run every scenario

```bash
pipeline/.venv/bin/python -m pipeline.scenarios
```

This takes about 3 minutes and is described in [9.2](#92-scenario-suite). If the Prefect server is running, every scenario also appears in the UI.

### Start over

Everything under `pipeline/out/` is derived. To reset the lake, the warehouse and the history, stop any running pipeline processes and delete the folder:

```bash
rm -rf pipeline/out
```

Then run step 2 again. This does not touch `dataset/`, the run logs or the Prefect server's own history, which lives in `~/.prefect`.

### Configuration

| Setting | Where | Default | Effect |
|---|---|---|---|
| `P17_PIPELINE_OUT` | environment | `pipeline/out` | where the lake, warehouse and logs are written |
| `P17_ALERT_WEBHOOK` | environment | unset | also POST every alert as `{"text": ...}` to a Slack, Discord or Teams incoming webhook |
| `P17_DESKTOP_ALERTS` | environment | unset | `1` also shows every alert as a macOS notification |
| `P17_INJECT_TRANSIENT` | environment | unset | a step name (`ingest` or `load_warehouse`). Fails that step once, to exercise the retry. For testing only. |
| `PREFECT_API_URL` | environment | `http://127.0.0.1:4200/api` | the Prefect server the flow reports to |
| `--source`, `--label` | `pipeline.run`, `pipeline.flow` | `dataset`, `manual` | what to read; free text stored with the run |
| `--cron` | `pipeline.flow --serve` | `0 * * * *` | schedule |
| `KEEP_BRONZE_RUNS` | `config.py` | 3 | raw snapshots kept on disk |
| `DRIFT_TOLERANCE` | `config.py` | 0.10 | row-count change between good runs that raises a warning |

## 8. Reading the results

**Run history and health:**

```bash
pipeline/.venv/bin/python -m pipeline.monitor -n 20
```

**Tables and columns:**

```bash
pipeline/.venv/bin/python -m pipeline.query --tables
pipeline/.venv/bin/python -m pipeline.query --describe silver.emails
```

**One email before and after cleaning, plus the cleaning counts:**

```bash
pipeline/.venv/bin/python -m pipeline.query --before-after
```

**Any SQL.** A mistyped query prints one line, not a traceback. For example, what arrived in the latest published run:

```bash
pipeline/.venv/bin/python -m pipeline.query "SELECT format, change, count(*) AS files, round(sum(bytes) / 1e6, 1) AS mb FROM bronze.ingest_manifest WHERE run_id = (SELECT max(run_id) FROM bronze.ingest_manifest) GROUP BY ALL ORDER BY files DESC"
```

Every check that did not pass, newest first:

```bash
pipeline/.venv/bin/python -m pipeline.query "SELECT r.label, r.status, q.gate, q.check_name, left(q.detail, 90) AS detail FROM ops.quality_checks q JOIN ops.pipeline_runs r USING (run_id) WHERE NOT q.passed ORDER BY r.started_at DESC LIMIT 20"
```

Model A against the baseline, recomputed from the task rows:

```bash
pipeline/.venv/bin/python -m pipeline.query "SELECT system, split, run, tasks, success_pct, reported_success_pct, leak_pct, p95_latency_s FROM gold.system_scores ORDER BY split, success_pct DESC"
```

**Plain files.** `pipeline/out/alerts.log` has one line per alert. `pipeline/out/runs.jsonl` has one JSON line per run, with its steps and checks.

**Prefect UI.** http://127.0.0.1:4200 shows runs, task states, retries and logs.

A run is in one of three states:

| Status | Meaning | Warehouse and Model A's data |
|---|---|---|
| `success` | every gate passed; loaded and published | updated |
| `failed` | a quality gate found bad data | unchanged, alert raised |
| `error` | a step crashed, for example the source is unreachable, after its retries | unchanged, alert raised |

## 9. Test cases and scenarios

### 9.1 Automated tests

`pipeline/tests/test_pipeline.py` has 7 tests and takes about 20 s.

| Test | What it checks |
|---|---|
| `test_email_split_reply_and_signature` | a quoted reply and a signature are split off from the email text |
| `test_email_split_newsletter_footer` | a newsletter footer is split off |
| `test_small_cleaners` | subjects, bill status and city names are cleaned |
| `test_redact_catches_every_format` | a secret is masked whether written with dashes, spaces or neither |
| `test_full_run_then_corrupted_runs_are_blocked` | a full run publishes the expected counts and Model A's 94.7%. A pasted secret is then blocked at gate 2 and a missing file at gate 1, and the warehouse and the served snapshot stay unchanged. |
| `test_overlapping_runs_wait_for_each_other` | two runs started together do not overlap, and both end correctly |
| `test_transient_failure_is_retried` | a failure in ingest is retried and the run completes |

### 9.2 Scenario suite

`python -m pipeline.scenarios` feeds the pipeline 28 inputs, one after another, on the real output folder. It checks each outcome:

- A good feed must be published.
- A bad feed must stop at the expected gate, leave the warehouse unchanged, publish nothing and raise an alert.
- A short-lived failure must be retried.

It then runs the 7 tests. It writes `pipeline/out/scenarios/report.html`, with charts and the full table, and `report.md`. It ends on a good run, so it leaves good data published. Each corrupted copy is deleted after its run. `--quick` skips the tests and makes 2 good runs instead of 5. `--no-prefect` runs without Prefect even when the server is up.

| Group | Scenario | What is fed | Expected |
|---|---|---|---|
| Good data | good runs 1 to 5, and a final good run | the real dataset | published; the same row counts and content every time |
| New data | edited email | one user edits one email, so one file changes | published; the manifest shows 1 changed file; the new text is in the warehouse |
| | good run after the edit | the real dataset again | published; the edit is gone again |
| Broken files | `missing-file` | the receipts CSV is deleted while the file index still lists it | blocked at gate 1 |
| | `broken-json` | calendar.json is cut in half | blocked at gate 1 |
| | `drop-user` | a whole user's folder is missing | blocked at gate 1 |
| | `empty-file` | emails.json is 0 bytes | blocked at gate 1 |
| | `bad-encoding` | a note contains bytes that are not UTF-8 | blocked at gate 1 |
| | `fake-image` | a photo is really text with a .png name | blocked at gate 1 |
| Bad content | `secret` | a registered secret is pasted into an email | blocked at gate 2 |
| | `duplicate-id` | two events share an id | blocked at gate 2 |
| | `bad-time` | an event ends before it starts | blocked at gate 2 |
| | `missing-field` | an event has no start time | blocked at gate 2 |
| | `wrong-type` | an email's recipient list is a string | blocked at gate 2 |
| | `real-address` | a sender outside the reserved `.example` domains | blocked at gate 2 |
| | `double-booking` | two confirmed events overlap | blocked at gate 2 |
| | `extra-email` | 151 emails where the contract says 150 | blocked at gate 2 |
| | `future-event` | an event moved to 2031 | blocked at gate 2 |
| Bad values | `decimal-comma` | a receipt amount written "3,28" | blocked at gate 3: the row cannot be parsed and is rejected |
| Failures around the data | ingest hiccup | one injected failure while copying files | retried, then published |
| | warehouse hiccup | one injected failure while loading DuckDB | retried, then published |
| | source missing | a source folder that does not exist | stopped after 3 attempts with status `error`; nothing published |
| | two runs at once | two runs start at the same moment | both published, one after the other, no overlap |

The latest results are in [SCENARIOS.md](SCENARIOS.md). On 7 Dec 2026, all 28 behaved as expected:

- 16 of 16 bad feeds were stopped: 6 at gate 1, 9 at gate 2 and 1 at gate 3.
- A good run took 3.8 s (median); a bad feed was stopped in 1.6 s (median).
- Peak memory was 271 MB.

### 9.3 Making a bad feed by hand

`corrupt.py` copies the dataset and breaks the copy in one of the 16 ways above. `dataset/` itself is never changed.

```bash
pipeline/.venv/bin/python -m pipeline.corrupt --list
pipeline/.venv/bin/python -m pipeline.corrupt --user user_26 --kind double-booking
```

It prints what it changed and the path of the copy. Run the pipeline on that path:

```bash
pipeline/.venv/bin/python -m pipeline.run --source pipeline/out/work/source_double-booking_user_26 --label bad-feed
```

Exit code 1, an alert and an unchanged `serving/current` are the expected result. Delete the copies afterwards:

```bash
pipeline/.venv/bin/python -m pipeline.corrupt --clean
```

To exercise a retry, set `P17_INJECT_TRANSIENT`:

```bash
P17_INJECT_TRANSIENT=ingest pipeline/.venv/bin/python -m pipeline.run --label retry-check
```

### 9.4 Behaviour to be aware of

- **A blocked run is not an outage.** Model A and the warehouse keep the last good data. Fix the source, and the next run, scheduled or manual, publishes again.
- **One bad user blocks everyone.** Gates apply to the whole snapshot, so one broken file holds back the refresh for all users.
- **A source that grows is blocked.** The contract fixes each user's counts, so an added email or event stops the run at gate 2 (see the `extra-email` scenario).
- **Warnings do not block.** Row counts moving more than 10% from the last good run, or missing run logs, raise an alert but the run still publishes.
- **Runs queue.** A run started while another is going waits for it. Nothing runs in parallel.
- **Scheduled runs need `--serve`.** Without terminal 2 from step 5, no scheduled runs happen. Scheduled runs whose time passed while it was stopped show as late in the UI.
- **An open connection blocks the load.** DuckDB lets one process write, or several processes read, but not both at once. While another process holds `p17.duckdb` open, even read-only (a notebook or a DuckDB shell), the load is retried twice and then the run stops. Close such connections when done, or read the Parquet files in `pipeline/out/lake/` instead.
- **Evaluation runs feed back in.** Any new folder under `model_a/runs/` or `baseline_reproduction/runs/` with `meta.json` and `scores.json` becomes part of the next run, and its scores are checked against the scorer's. Write trial runs elsewhere with `--out`.

## 10. Known gaps

What the checks above do not cover:

- **Unregistered secrets.** Masking and the leak check know only the 8 registered secrets per user. A new, made-up card number pasted into an email is not caught.
- **Wrong but well-formed values.** A receipt of 32.80 instead of 3.28 passes, because no check can know the true amount.
- **Photos are described by size only.** Their text is not extracted, which would need the local vision model.
- **Scale.** Measured with 50 users and 21 MB on one laptop. Larger volumes were not tested.
- **Sources are folders, not live APIs.** A real deployment would read calendar and mail APIs, and would need exact counts replaced by ranges in the contract.
- **The answer key passes through bronze.** The validator needs it. Only its metadata reaches the warehouse, in `restricted`.

## 11. Files in this folder

| File | What it does |
|---|---|
| `config.py` | paths (all under `pipeline/out/`, or `P17_PIPELINE_OUT`), sources, snapshot retention, drift tolerance |
| `ingest.py` | step 1: copy sources into bronze and write the manifest |
| `quality.py` | steps 2, 3 and 5: the three quality gates |
| `transform.py` | step 4: parsing, cleaning, masking, enrichment, gold SQL. Its `SILVER` dict is also the data dictionary. |
| `load.py` | steps 6 and 7: the warehouse transaction, publish, snapshot cleanup, table descriptions |
| `core.py` | the run itself: step order, run lock, retries, recording and alerts on any outcome |
| `monitor.py` | the `ops` schema, alerts, and the `python -m pipeline.monitor` report |
| `flow.py` | the Prefect flow and the hourly deployment (`--serve`, `--once`) |
| `run.py` | one run without Prefect |
| `query.py` | table list, column list, before-and-after view, any SQL |
| `corrupt.py` | 16 ways to break a copy of the dataset, for testing |
| `scenarios.py` | the 28-scenario suite and its HTML and Markdown report |
| `tests/test_pipeline.py` | the 7 automated tests |
| `requirements.txt` | pinned dependencies for `pipeline/.venv` |
| `SCENARIOS.md` | the latest scenario-suite results |
| `p17_data_pipeline_architecture.png` | the architecture diagram in section 1 |
| `MODEL_A_TEST.md` | step-by-step guide to testing Model A on the pipeline's output, on a 16 GB Mac |
| `PROGRESS.md` | build checklist |
