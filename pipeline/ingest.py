"""Step 1, ingest: land every raw source unchanged in the bronze zone and record what arrived.

Two sources:
  user_exports   each user's raw exports: calendar, emails, contacts (JSON), bills and receipts (CSV),
                 notes and statements (text), a flyer and a receipt (PNG photos), plus profile and consent
  eval_run_logs  the logs of every scored evaluation run (meta.json + scores.json per run folder)

Bronze keeps the files byte for byte. The manifest records, for every file: size, SHA-256, record count, whether it
parses, and whether it changed since the previous run.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from .config import RUN_LOG_DIRS, Paths

log = logging.getLogger("p17.pipeline")

FORMATS = {".json": "json", ".csv": "csv", ".txt": "text", ".md": "markdown", ".png": "image"}
MANIFEST = "_manifest.jsonl"


class IngestError(RuntimeError):
    pass


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _records(p: Path, fmt: str) -> int:
    """How many records a file holds. Raises if the file does not parse."""
    if fmt == "json":
        d = json.loads(p.read_text(encoding="utf-8"))
        return len(d) if isinstance(d, list) else 1
    if fmt == "csv":
        lines = [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]
        return max(0, len(lines) - 1)                     # rows without the header
    if fmt in ("text", "markdown"):
        return len(p.read_text(encoding="utf-8").splitlines())
    if fmt == "image":
        with Image.open(p) as im:
            im.verify()                                   # raises on a truncated or fake image
        return 1
    return 1


def _previous_manifest(paths: Paths, run_id: str) -> dict[str, str]:
    """rel_path -> sha256 of the newest earlier bronze run (to report new / changed / unchanged files)."""
    runs = sorted(d for d in paths.bronze.glob("run_id=*") if d.name != f"run_id={run_id}" and (d / MANIFEST).is_file())
    if not runs:
        return {}
    rows = [json.loads(ln) for ln in (runs[-1] / MANIFEST).read_text().splitlines() if ln.strip()]
    return {r["rel_path"]: r["sha256"] for r in rows}


def ingest(source: Path, paths: Paths, run_id: str) -> dict:
    source = Path(source)
    if not (source / "manifest.json").is_file() or not (source / "users").is_dir():
        raise IngestError(f"source {source} is not a PersonalOS-Sandbox export (needs manifest.json and users/)")

    dest = paths.bronze_run(run_id)
    if dest.exists():
        shutil.rmtree(dest)
    ds = dest / "dataset"
    ds.mkdir(parents=True)
    for name in ("manifest.json", "tools_spec.json"):
        if (source / name).is_file():
            shutil.copy2(source / name, ds / name)
    for sub in ("schema", "users"):
        if (source / sub).is_dir():
            shutil.copytree(source / sub, ds / sub)

    runs_landed = 0
    for home, root in RUN_LOG_DIRS.items():
        if not root.is_dir():
            continue
        for run_dir in sorted(root.glob("*/*")):
            if run_dir.parent.name == "sessions" or not run_dir.is_dir():
                continue
            if (run_dir / "meta.json").is_file() and (run_dir / "scores.json").is_file():
                t = dest / "run_logs" / home / run_dir.parent.name / run_dir.name
                t.mkdir(parents=True, exist_ok=True)
                for n in ("meta.json", "scores.json"):
                    shutil.copy2(run_dir / n, t / n)
                runs_landed += 1

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    prev = _previous_manifest(paths, run_id)
    rows = []
    for p in sorted(dest.rglob("*")):
        if not p.is_file() or p.name == MANIFEST:
            continue
        rel = p.relative_to(dest).as_posix()
        parts = rel.split("/")
        fmt = FORMATS.get(p.suffix.lower(), "other")
        try:
            n, ok, err = _records(p, fmt), True, None
        except Exception as e:                            # noqa: BLE001 - any parse failure is recorded, not raised
            n, ok, err = None, False, f"{type(e).__name__}: {e}"[:200]
        sha = _sha256(p)
        rows.append(dict(
            run_id=run_id,
            source="user_exports" if parts[0] == "dataset" else "eval_run_logs",
            user_id=parts[2] if parts[:2] == ["dataset", "users"] and len(parts) > 3 else None,
            rel_path=rel, format=fmt, bytes=p.stat().st_size, sha256=sha, records=n, parse_ok=ok, parse_error=err,
            restricted="/eval/" in rel,
            change=("new" if rel not in prev else "unchanged" if prev[rel] == sha else "changed") if prev else "first_run",
            ingested_at=now))
    (dest / MANIFEST).write_text("".join(json.dumps(r) + "\n" for r in rows))

    by = lambda key: {k: sum(1 for r in rows if r[key] == k) for k in sorted({r[key] for r in rows})}  # noqa: E731
    summary = dict(
        files=len(rows), bytes=sum(r["bytes"] for r in rows), users=len({r["user_id"] for r in rows if r["user_id"]}),
        eval_runs=runs_landed, by_source=by("source"), by_format=by("format"), change=by("change"),
        unparseable=[r["rel_path"] for r in rows if not r["parse_ok"]], bronze=str(dest))
    log.info("ingest: %d files (%.1f MB) from %d users and %d evaluation runs -> %s",
             summary["files"], summary["bytes"] / 1e6, summary["users"], runs_landed, dest)
    log.info("ingest: formats %s | changes since last run %s", summary["by_format"], summary["change"])
    return summary


def load_manifest(bronze_run: Path) -> list[dict]:
    return [json.loads(ln) for ln in (bronze_run / MANIFEST).read_text().splitlines() if ln.strip()]
