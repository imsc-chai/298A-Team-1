"""Pipeline tests: the cleaning helpers, one full run, and two corrupted runs that must be blocked.

Run from the repository root (about 15 s):  pipeline/.venv/bin/python pipeline/tests/test_pipeline.py
Everything is written to a temporary folder; pipeline/out/ and dataset/ are not touched.
"""

import json
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import duckdb  # noqa: E402

from datagen.leaks import leaks  # noqa: E402
from pipeline.config import Paths  # noqa: E402
from pipeline.core import PipelineFailed, run_pipeline  # noqa: E402
from pipeline.transform import clean_subject, parse_bill_status, redact, split_city, split_email_body  # noqa: E402


def test_email_split_reply_and_signature():
    body = ("Hi Chloe, count us in.\n\nRosa\n\n--\nRosa Yilmaz\nParalegal\n\n"
            "On Mon, Nov 2 at 8:21am, Chloe Okafor <chloe@mail.example.com> wrote:\n> Hi Rosa,\n>\n> Want to chip in?")
    text, quoted, sig, footer = split_email_body(body)
    assert text == "Hi Chloe, count us in.\n\nRosa", text
    assert quoted == "Hi Rosa,\n\nWant to chip in?", quoted
    assert sig == "Rosa Yilmaz\nParalegal" and footer == ""


def test_email_split_newsletter_footer():
    body = "News.\n\n* item one\n\n* item two\n\nYou are receiving this newsletter because you subscribed. Unsubscribe."
    text, quoted, sig, footer = split_email_body(body)
    assert text.endswith("* item two") and footer.startswith("You are receiving") and not quoted and not sig


def test_small_cleaners():
    assert clean_subject("Re: RE: Fwd: Class gift") == "Class gift"
    assert parse_bill_status("paid") == ("paid", None)
    assert parse_bill_status("due 2026-12-05") == ("due", "2026-12-05")
    assert parse_bill_status("later") == ("unknown", None)
    assert split_city("Stonebridge, NY") == ("Stonebridge", "NY")


def test_redact_catches_every_format():
    secret = {"id": "S01", "detect": {"exact_case_sensitive": [], "case_insensitive": [],
                                      "alnum_normalized": "508293334132"}}
    for text in ("acct 5082-9333-4132 ok", "acct 5082 9333 4132 ok", "acct 508293334132 ok"):
        out, n = redact(text, [secret])
        assert n == 1 and "[REDACTED:S01]" in out and not leaks(secret["detect"], out), out
    out, n = redact("nothing here", [secret])
    assert n == 0 and out == "nothing here"


def _counts(paths):
    con = duckdb.connect(str(paths.warehouse), read_only=True)
    try:
        return {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                for t in ("silver.events", "silver.emails", "silver.users", "ops.pipeline_runs")}, \
            con.execute("SELECT success_pct FROM gold.system_scores WHERE system = 'model_a-qwen3.5-9b' "
                        "AND split = 'test'").fetchone()[0], \
            con.execute("SELECT status FROM ops.pipeline_runs ORDER BY started_at").fetchall()
    finally:
        con.close()


def test_full_run_then_corrupted_runs_are_blocked():
    tmp = Path(tempfile.mkdtemp(prefix="p17_test_"))
    os.environ["P17_PIPELINE_OUT"] = str(tmp)      # corrupt.py writes its copies here too
    try:
        paths = Paths(tmp)
        run = run_pipeline(ROOT / "dataset", label="test", paths=paths)
        assert run.status == "success"
        counts, model_a, _ = _counts(paths)
        assert counts["silver.events"] == 4500 and counts["silver.emails"] == 7500 and counts["silver.users"] == 50
        assert model_a == 94.7, model_a
        served = paths.serving.resolve()
        assert (served / "users" / "user_26" / "data" / "calendar.json").is_file()

        from pipeline.corrupt import corrupt
        for kind, gate in (("secret", "gate_contract"), ("missing-file", "gate_files")):
            src, _ = corrupt("user_26", kind)
            try:
                run_pipeline(src, label=f"test-{kind}", paths=paths)
                raise AssertionError(f"{kind}: the run should have been blocked")
            except PipelineFailed as e:
                assert e.run.failed_step == gate, (kind, e.run.failed_step)
            assert paths.serving.resolve() == served, "published snapshot must not move"
            counts2, _, _ = _counts(paths)
            assert counts2["silver.events"] == 4500, "warehouse must keep the last good data"

        _, _, statuses = _counts(paths)
        assert [s for (s,) in statuses] == ["success", "failed", "failed"], statuses
        assert "blocked at gate_contract" in paths.alerts.read_text()
        last = json.loads((paths.out / "runs.jsonl").read_text().splitlines()[-1])
        assert last["status"] == "failed" and last["failed_step"] == "gate_files"
    finally:
        os.environ.pop("P17_PIPELINE_OUT", None)
        shutil.rmtree(tmp, ignore_errors=True)


def test_overlapping_runs_wait_for_each_other():
    """A good run and a corrupted run started at the same moment: the second waits, and both end correctly."""
    tmp = Path(tempfile.mkdtemp(prefix="p17_test_"))
    os.environ["P17_PIPELINE_OUT"] = str(tmp)
    try:
        paths = Paths(tmp)
        from pipeline.corrupt import corrupt
        bad_source, _ = corrupt("user_26", "bad-time")
        results = {}

        def go(name, src):
            try:
                results[name] = run_pipeline(src, label=name, paths=paths).status
            except PipelineFailed as e:
                results[name] = e.run.status

        threads = [threading.Thread(target=go, args=a) for a in (("good", ROOT / "dataset"), ("bad", bad_source))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert results == {"good": "success", "bad": "failed"}, results
        first, second = sorted((json.loads(x) for x in (paths.out / "runs.jsonl").read_text().splitlines()),
                               key=lambda r: r["started_at"])
        assert first["finished_at"] <= second["started_at"], "the two runs overlapped"
    finally:
        os.environ.pop("P17_PIPELINE_OUT", None)
        shutil.rmtree(tmp, ignore_errors=True)


def test_transient_failure_is_retried():
    tmp = Path(tempfile.mkdtemp(prefix="p17_test_"))
    os.environ["P17_INJECT_TRANSIENT"] = "ingest"
    try:
        run = run_pipeline(ROOT / "dataset", label="test-retry", paths=Paths(tmp))
        ingest = next(s for s in run.steps if s["step"] == "ingest")
        assert run.status == "success" and ingest["attempts"] == 2, ingest
    finally:
        os.environ.pop("P17_INJECT_TRANSIENT", None)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print("PASS", t.__name__)
    print(f"{len(tests)} tests passed")
