"""Look inside the warehouse (read-only, so it never blocks a pipeline run for long).

    pipeline/.venv/bin/python -m pipeline.query --tables                       # every table, row count, description
    pipeline/.venv/bin/python -m pipeline.query --describe silver.emails       # columns and types
    pipeline/.venv/bin/python -m pipeline.query --before-after                 # one email: raw file vs cleaned row
    pipeline/.venv/bin/python -m pipeline.query --demo                         # a few questions the warehouse answers
    pipeline/.venv/bin/python -m pipeline.query "SELECT archetype, cancelled_pct FROM gold.archetype_summary"
"""

from __future__ import annotations

import argparse
import json
import sys
import textwrap

import duckdb

from .config import default_paths

DEMO = {
    "Rows per table, and the time each was loaded": None,
    "Which user type cancels the most events?":
        "SELECT archetype, users, events_per_user, cancelled_pct, busy_hours_per_user FROM gold.archetype_summary "
        "ORDER BY cancelled_pct DESC",
    "Benchmark, recomputed from the run logs (test split)":
        "SELECT system, run, tasks, success_pct, reported_success_pct, leak_pct, unnecessary_ask_pct, p95_latency_s "
        "FROM gold.system_scores WHERE split = 'test' ORDER BY success_pct DESC",
    "Where Model A fails on test, by task category":
        "SELECT category, tasks, success_pct FROM gold.system_scores_by_category "
        "WHERE split = 'test' AND system = 'model_a-qwen3.5-9b' ORDER BY success_pct",
    "Grocery spend per user type (receipts)":
        "SELECT archetype, round(avg(total), 2) AS avg_grocery_spend FROM gold.spend_by_category "
        "WHERE category = 'groceries' GROUP BY archetype ORDER BY 2 DESC",
    "Busiest weekday across all calendars":
        "SELECT weekday, count(*) AS events FROM silver.events WHERE NOT is_cancelled GROUP BY weekday ORDER BY events DESC",
    "Files by consent (health files are never read)":
        "SELECT folder, consent, count(*) AS files, sum(lines) AS lines_read FROM silver.files GROUP BY ALL ORDER BY folder",
}


def connect():
    p = default_paths().warehouse
    if not p.is_file():
        sys.exit("no warehouse yet: run  pipeline/.venv/bin/python -m pipeline.run")
    return duckdb.connect(str(p), read_only=True)


def tables(con):
    con.sql("""SELECT schema_name || '.' || table_name AS "table", estimated_size AS "rows", comment AS description
               FROM duckdb_tables() ORDER BY schema_name <> 'bronze', schema_name <> 'silver', schema_name <> 'gold',
               schema_name, table_name""").show(max_width=220, max_rows=60)


def before_after(con):
    from .config import default_paths as dp
    rep = json.loads((dp().lake / "_last_transform_report.json").read_text())
    raw, clean = rep.get("sample_before"), rep.get("sample_after")
    if not raw:
        print("no sample in the last transform report")
        return
    print("BEFORE: the raw record in data/emails.json (bronze)\n" + textwrap.indent(json.dumps(raw, indent=1), "  "))
    print("\nAFTER: the same email as a row of silver.emails\n" + textwrap.indent(json.dumps(clean, indent=1), "  "))
    print("\nCleaning counts of the last run:")
    for k, v in rep["cleaning"].items():
        print(f"  {k:36} {v:>7,}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sql", nargs="?")
    ap.add_argument("--tables", action="store_true")
    ap.add_argument("--describe")
    ap.add_argument("--before-after", action="store_true")
    ap.add_argument("--demo", action="store_true")
    a = ap.parse_args()
    con = connect()
    try:
        if a.tables:
            tables(con)
        elif a.describe:
            con.sql(f"DESCRIBE {a.describe}").show(max_rows=60)
        elif a.before_after:
            before_after(con)
        elif a.demo:
            for title, sql in DEMO.items():
                print(f"\n{title}")
                tables(con) if sql is None else con.sql(sql).show(max_width=200)
        elif a.sql:
            con.sql(a.sql).show(max_width=220, max_rows=100)
        else:
            ap.print_help()
    except duckdb.Error as e:                         # a typo in a live query: one readable line, not a traceback
        print(f"SQL error: {str(e).splitlines()[0]}\nTip: --describe silver.events lists a table's columns.")
        return 1
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
