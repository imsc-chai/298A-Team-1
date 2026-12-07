"""Run the pipeline once, without Prefect (the same steps the Prefect flow runs).

    pipeline/.venv/bin/python -m pipeline.run                                    # the dataset in dataset/
    pipeline/.venv/bin/python -m pipeline.run --source pipeline/out/work/source_secret_user_26 --label corrupted

Exit code 0 = published, 1 = stopped by a quality gate or an error (the alert says why).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys

from .config import DEFAULT_SOURCE
from .core import PipelineFailed, run_pipeline


def setup_logging():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", default=str(DEFAULT_SOURCE), help="folder holding manifest.json and users/")
    ap.add_argument("--label", default="manual", help="free text stored with the run, e.g. demo or corrupted")
    args = ap.parse_args()
    setup_logging()
    try:
        run = run_pipeline(args.source, label=args.label)
    except PipelineFailed as e:
        print("\nRUN FAILED - nothing was published\n" + json.dumps(e.run.summary(), indent=1, default=str))
        return 1
    print("\nRUN SUCCEEDED\n" + json.dumps(run.summary(), indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
