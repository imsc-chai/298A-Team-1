"""The pipeline as a Prefect flow: a schedule, retries, a run history, logs and per-step timings in a web UI.

Three terminal tabs, from the repository root (see pipeline/README.md):
    1  pipeline/.venv/bin/prefect server start                       # UI at http://127.0.0.1:4200
    2  pipeline/.venv/bin/python -m pipeline.flow --serve            # registers the hourly schedule, then waits for runs
    3  (optional) pipeline/.venv/bin/python -m pipeline.flow --once  # one run now, shown in the same UI

Each step is a Prefect task: ingest and load_warehouse retry twice; the quality gates never retry (a failed check is a
verdict, not a hiccup). Our own log lines appear in the Prefect run logs, and every run is also written to the
warehouse (schema ops), so `python -m pipeline.monitor` works without Prefect.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

# Before Prefect is imported: show our logger's lines in Prefect's run logs, and send no usage analytics.
os.environ.setdefault("PREFECT_LOGGING_EXTRA_LOGGERS", "p17")
os.environ.setdefault("PREFECT_SERVER_ANALYTICS_ENABLED", "false")
os.environ.setdefault("PREFECT_API_URL", "http://127.0.0.1:4200/api")

from prefect import flow, task                                         # noqa: E402
from prefect.cache_policies import NO_CACHE                            # noqa: E402

from .core import PipelineFailed, run_pipeline                         # noqa: E402

logging.getLogger("p17").setLevel(logging.INFO)       # otherwise INFO lines (gate results) never reach Prefect

DEFAULT_CRON = "0 * * * *"                                             # every hour, on the hour


def _prefect_call(name, fn, args, retries):
    t = task(fn, name=name, task_run_name=name, retries=retries, retry_delay_seconds=2, cache_policy=NO_CACHE,
             log_prints=False)
    return t(*args)


@flow(name="p17-data-pipeline", flow_run_name="{label}", log_prints=True,
      description="PersonalOS-Sandbox: ingest -> gates -> transform -> gates -> DuckDB warehouse -> publish")
def p17_pipeline(source: str = "dataset", label: str = "scheduled") -> dict:
    try:
        return run_pipeline(source, label=label, call=_prefect_call).summary()
    except PipelineFailed as e:
        print(f"RUN {e.run.status.upper()}: {e.run.error}")
        raise


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--serve", action="store_true", help="register the schedule and wait for runs")
    mode.add_argument("--once", action="store_true", help="run once now")
    ap.add_argument("--cron", default=DEFAULT_CRON, help=f"schedule for --serve (default '{DEFAULT_CRON}')")
    ap.add_argument("--source", default="dataset")
    ap.add_argument("--label", default=None)
    a = ap.parse_args()
    if a.serve:
        p17_pipeline.serve(name="p17-hourly", cron=a.cron, tags=["p17", "data-pipeline"],
                           parameters={"source": a.source, "label": a.label or "scheduled"},
                           description="Hourly rebuild of the lake and warehouse from dataset/")
        return 0
    try:
        p17_pipeline(source=a.source, label=a.label or "manual")
    except PipelineFailed:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
