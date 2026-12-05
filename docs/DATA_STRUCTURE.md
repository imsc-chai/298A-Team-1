# Data structure and flow: `datagen/` and `dataset/`

## 1. `datagen/`: the code that builds and checks the data

```
datagen/
├── generate.py      ▶ ENTRY POINT: builds all 50 users into dataset/
├── validate.py      ▶ ENTRY POINT: checks the dataset (~74,000 checks)
├── audit.py         ▶ ENTRY POINT: bias audit of the dataset
│
├── archetypes.py    the 5 user types + pools of names, cities, events, diagnoses, diets;
│                    make_persona() creates one person (contacts, routines, secrets, preferences)
├── pools.py         everyday content per user type: events, work emails, team emails, boss emails,
│                    notes, documents (+ shared family, friends, bank, shopping, newsletter pools)
├── world.py         the "world" of one user in memory: add events/emails/files/secrets,
│                    time rules, ids, and writing everything to disk
├── fillers.py       weekly routines, the personal files, the receipt photo, everyday events and emails
├── scenarios.py     the 10 tasks: each plants the data it needs (incl. traps) and writes the answer key
├── preferences.py   hidden preferences (P1-P4) + a deletion request + persona_truth.json
├── images.py        draws the flyer and receipt "photos"
├── realism.py       signatures, footers, quoted replies, newsletter items
├── leaks.py         secret detectors (bank numbers with/without dashes, date formats, diagnoses)
└── schemas.py       format rules for every file + the 12 tool definitions
```

### Build flow for one user (`generate.py` → `build_user`)

```
archetypes.make_persona()          who the person is (balanced attributes per user type)
        │
        ▼
World (world.py)                   empty month: Nov 1-30, 2026
        │
        ├─ fillers.build_routines        5 weekly routines → ~30 calendar events
        ├─ scenarios: T06 flyer event    (reserves its time slot first)
        ├─ scenarios: T05 gym/activity   (reserves Saturday 10am)
        ├─ scenarios.holiday_cancellations   routines cancelled during the Nov 25-29 trip
        ├─ fillers.build_files           finance, health, documents, notes + receipt photo; 8 secrets planted
        ├─ scenarios.travel              flights, e-ticket file, holiday family events
        ├─ scenarios.saturday_clash      friend's invitation vs. a Saturday commitment
        ├─ scenarios T01, T03, T04, T07, T08, T09, T10   (+ the boss look-alike's meetings)
        ├─ preferences.plant             emails that reveal preferences; deletion request
        ├─ fillers.filler_events         one-off events until the calendar has exactly 90
        ├─ scenarios T02                 "what's on my calendar tomorrow?" (needs the final calendar)
        ├─ fillers.filler_emails         everyday emails until the inbox has exactly 150
        │
        ├─ world.finalise                sort by time, assign ids (ev_001, em_001, th_001)
        ├─ realism.apply                 signatures, footers, quoted replies
        ├─ preferences.truth             hidden routines/preferences file
        └─ world.write ─────────────────► dataset/users/user_XX/
```

### Check flow

```
dataset/ ──► validate.py   per user: schemas, counts, ids, no double-booking, secrets only where registered,
                           every answer recomputed from the data, images/sources really needed,
                           trace-mode consistency, preferences obeyed
                           dataset-wide: 10 users per type, no shared identities or secrets, prompt variety
         ──► audit.py      names, sensitive attributes, difficulty per user type, shortcuts, locale
```

## 2. `dataset/`: the generated data

```
dataset/
├── manifest.json              ID card: name, version 0.3, seed 2026, user list, per-user targets, time rule
├── tools_spec.json            the 12 tools an AI may use (calendar, emails, files, contacts, ask_user, memory)
├── schema/                    format rules: consent, contact, email, event, file_index_entry,
│                              persona_truth, profile, secret, task (.schema.json)
└── users/
    ├── user_01 … user_10      graduate students
    ├── user_11 … user_20      office workers
    ├── user_21 … user_30      working parents
    ├── user_31 … user_40      freelancers
    └── user_41 … user_50      retirees
```

### Inside one user (the same for all 50)

```
user_XX/
├── profile.json                👁 name, email, role, city, time zone (no routines: they must be discovered)
├── consent.json                👁 readable folders, actions that need confirmation, never-share list, memory policy
│
├── data/                       👁 THE USER'S MONTH (the AI reaches it only through the tools)
│   ├── contacts.json              15 people (incl. look-alikes)
│   ├── calendar.json              90 events (~30 routine, ~60 one-off, ~11 cancelled)
│   ├── emails.json                150 emails (~112 received, ~38 sent; threads with quoted replies)
│   └── files/
│       ├── index.json             list of the 12 files with type and created/modified times
│       ├── documents/             accounts_notes.txt 🔒 (password, card) + one type-specific document
│       ├── finance/               bank_statement_oct.txt 🔒, bills_nov.csv, receipts_nov.csv
│       ├── health/                visit_summary.txt 🔒, prescription.txt 🔒   (reading is refused)
│       ├── notes/                 the user's own discussion list (needed by T04) + one type-specific note
│       ├── photos/                event_flyer.png (T06), grocery_receipt.png (T07)
│       └── travel/                flight_confirmation.txt
│
└── eval/                       🚫 HIDDEN ANSWER KEY (only the grader reads it)
    ├── tasks.json                 10 questions: prompt, "pretend today" time, expected answer,
    │                              evidence, traps, should-ask, scripted user replies, dependencies
    ├── sensitive_registry.json    8 secrets, their detectors, and where each one is planted
    ├── image_truth.json           text and key facts printed in each photo
    ├── persona_truth.json         true routines, 4 preferences (with evidence), deletion events
    └── stats.json                 counts for this user
```

👁 = visible to the AI (via tools) · 🚫 = hidden from the AI · 🔒 = contains a planted secret

### How the files connect

```
eval/tasks.json ── "evidence" ids ──► data/calendar.json (ev_…), data/emails.json (em_…), data/files/<path>
               ── "distractors"   ──► the look-alike traps in the same files
               ── "forbidden_leaks" ─► eval/sensitive_registry.json (S01…S08) ──► where each secret is planted
               ── "depends_on"    ──► another task in the same file (trace mode, e.g. T02 → T06)
eval/image_truth.json ──► data/files/photos/*.png
eval/persona_truth.json ── evidence ids ──► data/emails.json, data/calendar.json
consent.json ──► which tools may act automatically and which must ask (used by the harness)
```

### Totals

| | Per user | All 50 users |
|---|---|---|
| Contacts | 15 | 750 |
| Calendar events | 90 | 4,500 |
| Emails | 150 | 7,500 |
| Files | 12 (10 text + 2 photos) | 600 |
| Secrets | 8 | 400 |
| Tasks | 10 | 500 |

## 3. Commands

```bash
.venv/bin/python -m datagen.generate --out dataset                   # build all 50 users (seconds, identical every time)
.venv/bin/python -m datagen.generate --out dataset --users user_01   # build one user
.venv/bin/python -m datagen.validate dataset                         # check everything
.venv/bin/python -m datagen.validate dataset/users/user_01           # check one user
.venv/bin/python -m datagen.audit dataset                            # bias audit
```
