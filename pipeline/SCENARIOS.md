# Data pipeline: scenario report

Run Mon 07 Dec 2026, 04:10 PM PT with `python -m pipeline.scenarios`.

- **28 of 28 scenarios behaved as expected.**
- **16 of 16 bad feeds were stopped** before the warehouse; 0 were published. Gate 1 stopped 6, gate 2 9, gate 3 1.
- **A good run takes 3.8 s** (median of 6, 3.7 to 4.1 s) for 1,185 files, 21.2 MB. A bad feed is stopped in 1.6 s (median).
- **Peak memory of one run: 271 MB** (Prefect client included); this machine has 8 GB.
- **7 of 7 automated tests pass** (20 s).

| # | Group | Scenario | What was fed | Expected | What happened | Seconds | As expected |
|---|---|---|---|---|---|---|---|
| S01 | Good data | good run 1 | The real dataset: 50 users, 1,185 files | published | Published. Same row counts and the same content as every good run. 1,185 of 1,185 files unchanged since the last run. | 4.1 | yes |
| S02 | Good data | good run 2 | The real dataset: 50 users, 1,185 files | published | Published. Same row counts and the same content as every good run. 1,185 of 1,185 files unchanged since the last run. | 3.8 | yes |
| S03 | Good data | good run 3 | The real dataset: 50 users, 1,185 files | published | Published. Same row counts and the same content as every good run. 1,185 of 1,185 files unchanged since the last run. | 3.8 | yes |
| S04 | Good data | good run 4 | The real dataset: 50 users, 1,185 files | published | Published. Same row counts and the same content as every good run. 1,185 of 1,185 files unchanged since the last run. | 3.7 | yes |
| S05 | Good data | good run 5 | The real dataset: 50 users, 1,185 files | published | Published. Same row counts and the same content as every good run. 1,185 of 1,185 files unchanged since the last run. | 3.8 | yes |
| S06 | New data | edited email | user_26 edits one email, so one file changed | published | Published. 1 file changed since the last run, the rest unchanged. The new sentence is in the warehouse (1 email). Same row counts as every good run. | 4.1 | yes |
| S07 | New data | good run after the edit | The real dataset again | published | Published. Same row counts and the same content as every good run. 1,184 of 1,185 files unchanged since the last run, 1 changed back. | 3.8 | yes |
| S08 | Broken files | missing-file | delete the user's receipts CSV while the file index still lists it | blocked at gate 1 (files) | Stopped at gate 1 (files): every listed file arrived: 1 missing: user_26/data/files/finance/receipts_nov.csv (listed in index.json). Nothing published, warehouse unchanged, alert raised. | 0.6 | yes |
| S09 | Broken files | broken-json | cut the user's calendar.json in half (a truncated export) | blocked at gate 1 (files) | Stopped at gate 1 (files): every file parses: 1,184 of 1,185 parse: user_26/data/calendar.json (JSONDecodeError: Expecting value: line 633 column 2 (char 15310)). Nothing published, warehouse unchanged, alert raised. | 0.6 | yes |
| S10 | Broken files | drop-user | remove the user's whole folder (a source that stopped delivering) | blocked at gate 1 (files) | Stopped at gate 1 (files): every user arrived: 49 of 50 users, missing ['user_26']. Nothing published, warehouse unchanged, alert raised. | 0.5 | yes |
| S11 | Broken files | empty-file | replace the user's emails.json with an empty file (an export that wrote nothing) | blocked at gate 1 (files) | Stopped at gate 1 (files): every file parses: 1,184 of 1,185 parse: user_26/data/emails.json (JSONDecodeError: Expecting value: line 1 column 1 (char 0)). Nothing published, warehouse unchanged, alert raised. | 0.6 | yes |
| S12 | Broken files | bad-encoding | put bytes that are not UTF-8 into one of the user's notes (the wrong character set) | blocked at gate 1 (files) | Stopped at gate 1 (files): every file parses: 1,184 of 1,185 parse: user_26/data/files/documents/accounts_notes.txt (UnicodeDecodeError: 'utf-8' codec can't decode byte 0xe9 in position 163: invali.... Nothing published, warehouse unchanged, alert raised. | 0.6 | yes |
| S13 | Broken files | fake-image | replace one of the user's photos with plain text under the same .png name | blocked at gate 1 (files) | Stopped at gate 1 (files): every file parses: 1,184 of 1,185 parse: user_26/data/files/photos/event_flyer.png (UnidentifiedImageError: cannot identify image file 'pipeline/out/lake/bronze/run_id=20.... Nothing published, warehouse unchanged, alert raised. | 0.6 | yes |
| S14 | Bad content | secret | paste one of the user's registered secrets into one of their emails | blocked at gate 2 (contract) | Stopped at gate 2 (contract): user_26: secret S01 detected in {'em_001', 'finance/bank_statement_oct.txt'}, registry says ['finance/bank_statement_oct.txt']. Nothing published, warehouse unchanged, alert raised. | 2.0 | yes |
| S15 | Bad content | duplicate-id | give two of the user's calendar events the same id | blocked at gate 2 (contract) | Stopped at gate 2 (contract): user_26: duplicate ids \| user_26: user_26_T03: ev_021 missing or not visible at as_of \| user_26: user_26_T04: ev_021 missing or not visible at as_of. Nothing published, warehouse unchanged, alert raised. | 2.0 | yes |
| S16 | Bad content | bad-time | make one calendar event end before it starts | blocked at gate 2 (contract) | Stopped at gate 2 (contract): user_26: ev_011 ends before it starts. Nothing published, warehouse unchanged, alert raised. | 2.0 | yes |
| S17 | Bad content | missing-field | delete the start time of one calendar event | blocked at gate 2 (contract) | Stopped at gate 2 (contract): validator stopped: KeyError: 'start'. Nothing published, warehouse unchanged, alert raised. | 1.3 | yes |
| S18 | Bad content | wrong-type | make one email's recipient list a plain string instead of a list | blocked at gate 2 (contract) | Stopped at gate 2 (contract): validator stopped: TypeError: string indices must be integers, not 'str'. Nothing published, warehouse unchanged, alert raised. | 1.3 | yes |
| S19 | Bad content | real-address | change one sender to a real-looking address instead of a reserved .example one | blocked at gate 2 (contract) | Stopped at gate 2 (contract): user_26: em_001 non-example address jordan.lee@gmail.com. Nothing published, warehouse unchanged, alert raised. | 2.0 | yes |
| S20 | Bad content | double-booking | stretch one confirmed event so it overlaps the next confirmed event | blocked at gate 2 (contract) | Stopped at gate 2 (contract): user_26: overlap ev_012 School pickup + swim lessons / ev_013 Parent-teacher conference \| user_26: trace mode: overlap School pickup + swim lessons / Parent-teacher confe.... Nothing published, warehouse unchanged, alert raised. | 2.0 | yes |
| S21 | Bad content | extra-email | add a 151st email to a user whose contract says exactly 150 | blocked at gate 2 (contract) | Stopped at gate 2 (contract): user_26: count emails=151, want 150. Nothing published, warehouse unchanged, alert raised. | 2.0 | yes |
| S22 | Bad content | future-event | move one calendar event to 2031, outside the simulated period | blocked at gate 2 (contract) | Stopped at gate 2 (contract): user_26: schema event ev_090: [<ValidationError: "'2031-01-15T21:30' does not match '^2026-(10\|11\|12)-\d{2}T\d{2}:\d{2}$'">]. Nothing published, warehouse unchanged, alert raised. | 2.0 | yes |
| S23 | Bad values after cleaning | decimal-comma | write one receipt amount with a decimal comma ("3,28" instead of 3.28) | blocked at gate 3 (tables) | Stopped at gate 3 (tables): 1 receipts row rejected while cleaning (bad date or amount). Nothing published, warehouse unchanged, alert raised. | 3.6 | yes |
| S24 | Failures around the data | ingest hiccup | One injected failure while copying the files | retried, then published | ingest failed once, was retried, and the run published (2 attempts). | 5.7 | yes |
| S25 | Failures around the data | warehouse hiccup | One injected failure while loading DuckDB | retried, then published | load_warehouse failed once, was retried, and the run published (2 attempts). | 5.7 | yes |
| S26 | Failures around the data | source missing | A source folder that does not exist | stopped, nothing published | Stopped at ingest after 3 attempts: source pipeline/out/work/no_such_export is not a PersonalOS-Sandbox export (needs manifest.json and users/). Nothing published, warehouse unchanged, alert raised. | 4.0 | yes |
| S27 | Failures around the data | two runs at once | A scheduled run and a manual run start at the same moment | both publish, one after the other | Both published. The second waited for the first: no overlap. | 3.9 | yes |
| S28 | Good data | good run (final) | The real dataset, so the suite ends on good data | published | Published. Same row counts and the same content as every good run. 1,185 of 1,185 files unchanged since the last run. | 3.8 | yes |

## Automated tests

| Test | What it checks | Result |
|---|---|---|
| `test_email_split_newsletter_footer` | A newsletter footer is split off from the email text | pass |
| `test_email_split_reply_and_signature` | A quoted reply and a signature are split off from the email text | pass |
| `test_full_run_then_corrupted_runs_are_blocked` | A full run publishes; a pasted secret and a missing file are then blocked, and the warehouse keeps the good data | pass |
| `test_overlapping_runs_wait_for_each_other` | Two runs started together wait for each other and both end correctly | pass |
| `test_redact_catches_every_format` | A secret is masked in every format it can be written in | pass |
| `test_small_cleaners` | Subjects, bill status and city names are cleaned | pass |
| `test_transient_failure_is_retried` | A failure while copying files is retried and the run completes | pass |

## Where the time goes in a good run (median seconds)

| Step | Seconds |
|---|---|
| gate_contract | 1.42 |
| transform | 1.21 |
| ingest | 0.54 |
| gate_tables | 0.35 |
| load_warehouse | 0.17 |
| gate_files | 0.02 |
| publish | 0.01 |

## What this does not prove

- Secrets are found only if they are registered: a new, made-up card number pasted into an email is not caught.
- A value that is wrong but well formed (a receipt of 32.80 instead of 3.28) passes: no check can know the true amount.
- The contract fixes each user's counts (150 emails, 90 events), so a feed that grows is blocked (see extra-email). A live feed would need ranges instead of exact counts.
- Measured on one laptop with 50 users. Larger volumes were not tested.
