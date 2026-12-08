# Data pipeline: progress

Branch `savitha/demo-pipeline`. Every file is new and under `pipeline/`; no existing project file was changed.
Each step is ticked only after it ran and the evidence was checked. Numbers are from 7 Dec 2026, on an M1 MacBook Air with 8 GB.

## Build

- [x] **1. Environment.** `pipeline/.venv` on Python 3.13, using `pipeline/requirements.txt` (duckdb 2.0.1, prefect 3.9.6). It is separate from the project's `.venv`.
- [x] **2. Ingestion** (`ingest.py`). Run logs: 12 runs from `model_a/runs` and `baseline_reproduction/runs`.
  - 1,185 files (21.2 MB) from 50 users land unchanged in `lake/bronze/run_id=<id>/`.
  - Each file gets a manifest row: SHA-256, records, whether it parses, and whether it is new, changed or unchanged.
- [x] **3. Gate 1, files** (`quality.gate_files`). Every file parses, all 50 users arrived, and every file in `index.json` is present.
- [x] **4. Gate 2, contract** (`quality.gate_contract`). `datagen/validate.py` runs unchanged on the raw snapshot: 74,163 checks passed.
- [x] **5. Transformation** (`transform.py`). It writes 10 silver tables, 6 gold tables and 1 restricted table as Parquet.
  - Emails: 1,798 quoted replies, 3,273 signatures and 1,577 footers split off; 50 secrets masked.
  - 16,500 timestamps converted to UTC and 4,673 senders matched to contacts.
  - 100 consent-denied files not read; 0 duplicates and 0 rejected rows.
- [x] **6. Gate 3, tables** (`quality.gate_tables`). All 24 checks pass, including:
  - scores recomputed from the logs equal the scorer's: Model A test 94.7%, OpenJarvis 46.0% and 49.3%.
  - no secret left after masking.
  - consent respected.
- [x] **7. Warehouse** (`load.py`). DuckDB `out/warehouse/p17.duckdb` is loaded in one transaction.
  - Schemas: bronze, silver, gold, restricted and ops, with 17 data tables plus 4 ops tables.
  - Every table has a description (`query --tables`).
- [x] **8. Publish.** Lake tables are swapped in and `lake/serving/current` points at the checked snapshot. The 3 newest raw runs are kept.
  - Model A's loader reads the served snapshot: `user_26` has 90 events and 150 emails.
- [x] **9. Monitoring** (`monitor.py`, `flow.py`).
  - `ops.pipeline_runs`, `step_runs`, `quality_checks` and `alerts` are filled, plus `runs.jsonl` and `alerts.log`.
  - Optional alerts go to a webhook or a macOS pop-up.
  - The Prefect deployment `p17-hourly` (cron `0 * * * *`) is served, and its runs and steps show in the UI at 127.0.0.1:4200.
- [x] **10. Failure handling.** All 6 corruption types are blocked, and the warehouse and the served snapshot stay unchanged.
  - Gate 2 stops `secret`, `duplicate-id` and `bad-time`.
  - Gate 1 stops `missing-file`, `broken-json` and `drop-user`.
  - An injected transient failure in ingest is retried once, and the run completes.
  - Two runs started together no longer overlap: the second waits for the first, and both end correctly.
  - A mistyped query prints one line ("SQL error: …"), not a Python traceback.
- [x] **11. Tests.** `pipeline/tests/test_pipeline.py`: 7 of 7 pass in about 20 s.
- [x] **12. Docs.** `pipeline/README.md` covers setup, the three-tab Prefect run, the 5-minute demo script and the limits.
- [x] **13. Every scenario** (`scenarios.py`). One command feeds the pipeline 28 inputs and writes a report with charts. On 7 Dec all 28 behaved as expected, through Prefect ([SCENARIOS.md](SCENARIOS.md)).
  - 16 bad feeds were stopped: 6 at gate 1, 9 at gate 2 and 1 at gate 3. None was published, and the warehouse stayed unchanged.
  - A valid edit was published, then removed again by the next good run.
  - Two injected failures were retried. A missing source stopped the run, and two simultaneous runs did not overlap.
  - A good run took 3.8 s (median of 6). A bad feed was stopped in 1.6 s (median). Peak memory was 271 MB.
  - 10 new corruption types were added to `corrupt.py`, making 16 in all.

## Before the demo (Tue 8 Dec, 9 am)

- [ ] The A8 slides say "data pipeline" with this diagram and the measured numbers (due Mon 7 Dec, 11:59 pm).
- [ ] The person presenting the pipeline runs the 5-minute script once, end to end, on the demo laptop.
- [ ] The demo laptop has `pipeline/.venv`, a fresh good run, and the Prefect server and `--serve` already started.
- [ ] Merge or demo straight from `savitha/demo-pipeline`: the team decides.
