"""Where the pipeline reads from and writes to.

Everything the pipeline writes stays under pipeline/out/ (git-ignored). Set P17_PIPELINE_OUT to write somewhere else
(the tests do this).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # repository root
DEFAULT_SOURCE = ROOT / "dataset"                      # the raw exports of the 50 synthetic users
RUN_LOG_DIRS = {                                       # second source: evaluation run logs
    "model_a": ROOT / "model_a" / "runs",
    "openjarvis": ROOT / "baseline_reproduction" / "runs",
}
KEEP_BRONZE_RUNS = 3                                   # raw snapshots kept on disk (the published one is never deleted)
DRIFT_TOLERANCE = 0.10                                 # row counts may move 10% between good runs before a warning


@dataclass(frozen=True)
class Paths:
    out: Path

    @property
    def lake(self) -> Path:
        return self.out / "lake"

    @property
    def bronze(self) -> Path:            # raw files exactly as they arrived, one folder per run
        return self.lake / "bronze"

    @property
    def silver(self) -> Path:            # cleaned, typed tables (Parquet) from the last good run
        return self.lake / "silver"

    @property
    def gold(self) -> Path:              # summary tables (Parquet) from the last good run
        return self.lake / "gold"

    @property
    def restricted(self) -> Path:        # answer-key metadata, kept apart from model-facing data
        return self.lake / "restricted"

    @property
    def staging(self) -> Path:           # a run's output before it passes the quality gates
        return self.lake / "_staging"

    @property
    def serving(self) -> Path:           # symlink: the last raw snapshot that passed every gate (Model A reads this)
        return self.lake / "serving" / "current"

    @property
    def warehouse(self) -> Path:
        return self.out / "warehouse" / "p17.duckdb"

    @property
    def alerts(self) -> Path:
        return self.out / "alerts.log"

    @property
    def work(self) -> Path:              # scratch space, e.g. corrupted copies for the demo
        return self.out / "work"

    def bronze_run(self, run_id: str) -> Path:
        return self.bronze / f"run_id={run_id}"

    def staged(self, run_id: str) -> Path:
        return self.staging / f"run_id={run_id}"


def default_paths() -> Paths:
    return Paths(Path(os.environ.get("P17_PIPELINE_OUT", ROOT / "pipeline" / "out")).resolve())


def resolve_source(source: str | Path) -> Path:
    """Relative paths are read from the repository root, so the flow works from any folder."""
    p = Path(source)
    return (p if p.is_absolute() else ROOT / p).resolve()
