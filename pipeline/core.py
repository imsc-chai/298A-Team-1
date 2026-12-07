"""The pipeline's steps in order, shared by the plain runner (run.py) and the Prefect flow (flow.py).

  1 ingest            land raw files in bronze                       retried twice (file system hiccups)
  2 gate_files        every file arrived and parses                  stops the run on error
  3 gate_contract     datagen/validate.py on the raw snapshot        stops the run on error
  4 transform         clean, enrich, aggregate, write Parquet
  5 gate_tables       checks on the cleaned tables                   stops the run on error
  6 load_warehouse    DuckDB, one transaction                        retried twice (warehouse locked by a reader)
  7 publish           swap lake tables, point serving/current at this snapshot

Whatever happens, the run, its steps, checks and alerts are recorded (monitor.record) and old snapshots are trimmed.
"""

from __future__ import annotations

import fcntl                                              # macOS and Linux; the team's machines are Macs
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import load as L
from . import monitor
from .config import DEFAULT_SOURCE, KEEP_BRONZE_RUNS, Paths, default_paths, resolve_source
from .ingest import ingest
from .quality import Check, GateFailed, gate_contract, gate_files, gate_tables
from .transform import transform

log = logging.getLogger("p17.pipeline")


class PipelineFailed(RuntimeError):
    def __init__(self, run: "RunRecord"):
        self.run = run
        super().__init__(f"run {run.run_id} {run.status} at step {run.failed_step}: {run.error}")


@dataclass
class RunRecord:
    run_id: str
    label: str
    source: Path
    started_at: str
    status: str = "running"
    failed_step: str | None = None
    error: str | None = None
    finished_at: str | None = None
    duration_s: float | None = None
    files: int | None = None
    mb: float | None = None
    row_counts: dict = field(default_factory=dict)
    published: str | None = None
    steps: list = field(default_factory=list)
    checks: list = field(default_factory=list)
    alerts: list = field(default_factory=list)

    def as_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if k != "checks"}
        d["checks"] = [c.as_row() for c in self.checks]
        return d

    def summary(self) -> dict:
        failed = [f"{c.name}: {c.detail}" for c in self.checks if not c.passed]
        return dict(run_id=self.run_id, status=self.status, failed_step=self.failed_step, error=self.error,
                    seconds=self.duration_s, files=self.files, rows=self.row_counts, checks_failed=failed,
                    published=self.published)


def new_run_id() -> str:
    t = datetime.now(timezone.utc)
    return t.strftime("%Y%m%dT%H%M%S") + f"{t.microsecond // 1000:03d}Z"


def plain_call(name: str, fn: Callable, args: tuple, retries: int):
    for attempt in range(retries + 1):
        try:
            return fn(*args)
        except GateFailed:
            raise                                         # a failed check is a verdict, not a hiccup: no retry
        except Exception as e:                            # noqa: BLE001
            if attempt == retries:
                raise
            log.warning("%s failed (%s); retry %d of %d in 2 s", name, e, attempt + 1, retries)
            time.sleep(2)


def run_pipeline(source: str | Path = DEFAULT_SOURCE, label: str = "manual", paths: Paths | None = None,
                 call: Callable = plain_call) -> RunRecord:
    """One run at a time: a second run (a scheduled one, a click in the UI, the command line) waits for the first.
    Without this, one run's cleanup could delete the other run's staged tables."""
    paths = paths or default_paths()
    paths.out.mkdir(parents=True, exist_ok=True)
    with open(paths.out / ".run.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)                  # released when the file closes, also on failure
        return _run_locked(source, label, paths, call)


def _run_locked(source: str | Path, label: str, paths: Paths, call: Callable) -> RunRecord:
    source = resolve_source(source)
    run = RunRecord(run_id=new_run_id(), label=label, source=source, started_at=monitor.now())
    t_start = time.time()
    log.info("run %s started | source %s | label %s", run.run_id, source, label)

    def step(name: str, fn: Callable, *args, retries: int = 0):
        attempts = [0]

        def attempt(*a):
            attempts[0] += 1
            if os.environ.get("P17_INJECT_TRANSIENT") == name and attempts[0] == 1:
                # test hook, off unless the variable is set: one fake hiccup so the retry can be seen live
                raise RuntimeError(f"injected transient failure in {name} (P17_INJECT_TRANSIENT) - should be retried")
            return fn(*a)

        attempt.__name__ = name
        t0, started = time.time(), monitor.now()
        try:
            out = call(name, attempt, args, retries)
        except Exception as e:
            run.steps.append(dict(step=name, status="failed", attempts=attempts[0], started_at=started,
                                  duration_s=round(time.time() - t0, 3), detail=str(e)[:500]))
            run.failed_step = run.failed_step or name
            raise
        run.steps.append(dict(step=name, status="ok", attempts=attempts[0], started_at=started,
                              duration_s=round(time.time() - t0, 3), detail=None))
        if isinstance(out, list) and out and isinstance(out[0], Check):
            run.checks += out
        return out

    try:
        bronze = paths.bronze_run(run.run_id)
        got = step("ingest", ingest, source, paths, run.run_id, retries=2)
        run.files, run.mb = got["files"], round(got["bytes"] / 1e6, 2)
        step("gate_files", gate_files, bronze)
        step("gate_contract", gate_contract, bronze / "dataset")
        report = step("transform", transform, bronze, paths.staged(run.run_id))
        run.row_counts = dict(report["rows"])
        previous = monitor.last_good_counts(paths)
        step("gate_tables", gate_tables, paths.staged(run.run_id), bronze / "dataset", report, previous)
        step("load_warehouse", L.load, paths, run.run_id, paths.staged(run.run_id), retries=2)
        run.published = step("publish", L.publish, paths, run.run_id)
        run.status = "success"
        for c in run.checks:
            if not c.passed and c.severity == "warn":
                run.alerts.append(monitor.alert(paths, run.run_id, "warning", f"{c.name}: {c.detail}"))
    except GateFailed as g:
        run.checks += [c for c in g.checks if c not in run.checks]
        run.status, run.error = "failed", str(g)
        run.alerts.append(monitor.alert(paths, run.run_id, "error",
                                        f"blocked at {run.failed_step}; warehouse and published data unchanged. {g}"))
    except Exception as e:                                # noqa: BLE001 - any crash is recorded and alerted
        run.status, run.error = "error", f"{type(e).__name__}: {e}"
        run.alerts.append(monitor.alert(paths, run.run_id, "error",
                                        f"crashed at {run.failed_step}: {run.error}; warehouse and published data unchanged"))
    finally:
        run.finished_at = monitor.now()
        run.duration_s = round(time.time() - t_start, 2)
        try:
            L.cleanup(paths, KEEP_BRONZE_RUNS, run.run_id)
        finally:
            monitor.record(paths, run)
    log.info("run %s %s in %.1f s", run.run_id, run.status.upper(), run.duration_s)
    if run.status != "success":
        raise PipelineFailed(run)
    return run
