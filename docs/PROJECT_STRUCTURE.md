# Project structure and flow

Project 17: Privacy-Preserving Personal AI Operating System. This semester's scope:
reproduce the baseline paper (OpenJarvis), then build and evaluate Model A
(retrieval-augmented hierarchical planner).

Legend: ✅ done · ⏳ planned (not built yet)

## 1. Folder structure

```
ProjectFolder/
│
├── Baseline Paper.pdf                    ✅ OpenJarvis paper (arXiv 2605.17172) to reproduce (local only, not in git)
├── Project Requirement Photo.png         ✅ project spec (#17) (local only, not in git)
│
├── docs/                                 ✅ documentation, reusable in the report
│   ├── PROJECT_STRUCTURE.md              ✅ this file
│   ├── DATASHEET.md                      ✅ what the dataset contains, rules, coverage, limitations
│   ├── DATA_STRUCTURE.md                 ✅ datagen/ + dataset/ structure and flow
│   ├── ENGINE.md                         ✅ the evaluation engine
│   ├── BIAS_AUDIT.md                     ✅ bias audit: 10 issues found and fixed, remaining limitations
│   ├── model_a_architecture.html         ✅ diagram: how one request flows through Model A
│   └── model_a_core.html                 ✅ diagram: Model A's core ideas + one question traced step by step
│
├── datagen/                              ✅ CODE that creates and checks the dataset
│   ├── archetypes.py                     5 user types, name/city pools, makes each persona
│   ├── pools.py                          everyday content per type (events, emails, notes)
│   ├── world.py                          in-memory world of one user + saving to disk
│   ├── fillers.py                        routines, files, everyday events and emails
│   ├── scenarios.py                      the 10 tasks + the data each task needs
│   ├── preferences.py                    hidden preferences + deletion request
│   ├── images.py                         renders flyer and receipt "photos"
│   ├── realism.py                        signatures, footers, quoted replies, newsletters
│   ├── leaks.py                          secret-leak detectors (reused by the harness)
│   ├── schemas.py                        file-format rules + the 12 tool definitions
│   ├── generate.py                       ▶ BUILD the dataset
│   ├── validate.py                       ▶ CHECK the dataset (~74,000 checks)
│   └── audit.py                          ▶ BIAS AUDIT of the dataset
│
├── dataset/                              ✅ OUTPUT: our synthetic data v0.3, seed 2026 (Parts 2 + 3)
│   ├── manifest.json                     ID card: version, seed, user list, dev/val/test split, rules
│   ├── tools_spec.json                   the 12 tools every agent must use
│   ├── schema/                           9 format-rule files
│   └── users/                            50 users
│       ├── user_01 … user_10             graduate students
│       ├── user_11 … user_20             office workers
│       ├── user_21 … user_30             working parents
│       ├── user_31 … user_40             freelancers
│       └── user_41 … user_50             retirees
│           │
│           └── user_XX/                  ── one user (same layout for all 50) ──
│               ├── profile.json          👁 name, role, city, time zone
│               ├── consent.json          👁 what may be read / done / never shared
│               ├── data/                 👁 the user's month (the AI reaches it ONLY via the tools)
│               │   ├── contacts.json         15 people
│               │   ├── calendar.json         90 events
│               │   ├── emails.json           150 emails
│               │   └── files/                12 files + index.json
│               │       ├── documents/        accounts_notes.txt 🔒, <type-specific doc>
│               │       ├── finance/          bank_statement_oct.txt 🔒, bills_nov.csv, receipts_nov.csv
│               │       ├── health/           visit_summary.txt 🔒, prescription.txt 🔒   (AI is refused)
│               │       ├── notes/            <own list for T04>, <type-specific note>
│               │       ├── photos/           event_flyer.png, grocery_receipt.png   (multimodal)
│               │       └── travel/           flight_confirmation.txt
│               └── eval/                 🚫 hidden answer key: only the grader reads it
│                   ├── tasks.json            10 questions + expected answers
│                   ├── sensitive_registry.json   8 secrets + leak detectors
│                   ├── image_truth.json      what is written in each photo
│                   ├── persona_truth.json    true routines, preferences, deletion events (future models)
│                   └── stats.json            counts
│
├── baseline/                             ✅ PART 1: reproduce the paper on ITS benchmark (see baseline/SETUP.md)
│   ├── OpenJarvis/                       ✅ cloned OpenJarvis v1.0.0 (commit e97088f), not edited
│   ├── pinchbench_23tasks/               ✅ PinchBench snapshot used (23 tasks)
│   ├── config/                           ✅ condition (c) config, one copy per run
│   ├── run_eval.py                       ✅ launcher (3 documented adjustments)
│   └── results/                          ✅ 5 runs: 71.5% ± 3.4 (paper: 87.9%)
│
├── baseline_reproduction/                ✅ PART 2: OpenJarvis on OUR dataset (see its README.md)
│   ├── agent.py                          ✅ adapter: our 12 tools → OpenJarvis's native_openhands agent
│   └── runs/test/                        ✅ test run: 46.0%
│
├── harness/                              ✅ the evaluation engine (see docs/ENGINE.md)
│   ├── data.py                           ✅ reads a user's data (agents never get eval/)
│   ├── tools.py                          ✅ the 12 tools (time filter, consent checks, leak scan, memory)
│   ├── session.py                        ✅ working copy (sticky notes), undo, save/load/reset
│   ├── user_sim.py                       ✅ scripted replies to ask_user (evaluation) · you type the reply (demo)
│   ├── agent.py                          ✅ interface every system implements
│   ├── run_eval.py                       ✅ runs a system on a split or chosen users (independent or trace mode)
│   └── score.py                          ✅ compares results with eval/ → metrics
│
├── agents/                               registry of the systems being compared
│   ├── __init__.py                       ✅ get_agent("model_a" | "openjarvis" | ablations | test agents)
│   └── test_agents.py                    ✅ oracle / null / leaky (engine self-tests)
│
├── model_a/                              ✅ PART 3: retrieval-augmented hierarchical planner
│   ├── index.py                          ✅ on-device retrieval: keyword + embedding search, photo transcripts
│   ├── dates.py                          ✅ relative dates resolved in code ("this Thursday", "tomorrow")
│   ├── llm.py                            ✅ local model wrapper (Qwen3.5-9B via Ollama)
│   ├── planner.py                        ✅ plan (general steps) + reflect (follow-up lookups)
│   ├── executor.py                       ✅ gather, compute in code, act, safety check, undo
│   ├── agent.py                          ✅ plugs Model A into the engine (+ 3 ablation versions)
│   ├── chat_suite.py                     ✅ practice question suite (dev users only)
│   ├── eval_retrieval.py                 ✅ measures the retriever alone (recall of answer-key evidence)
│   └── runs/                             ✅ Model A results (each run folder: results.jsonl, meta.json, run.log,
│       │                                    scores.json, score.txt)
│       ├── dev/                          dev runs 1, 3–6 (tuned on; 85 → 100%)
│       ├── val/                          validation run 1 (90%)
│       ├── test/                         test run 1 (94.7%) + 3 ablations (49 / 68 / 79%)
│       └── sessions/<name>/              saved demo sessions (created by the demo)
│
├── cache/model_a/                        ✅ saved embeddings + photo transcripts (computed once; not in git, rebuilt automatically)
│
├── demo/                                 ✅ live terminal demo for the presentation
│   └── demo.py                           ✅ chat as a user with a "pretend today" date (shows each stage live)
│
├── tests/test_harness.py                 ✅ engine unit tests
├── recycle_bin/                          old files kept but not used (v0.2 data, old runs, practice suite; not in git)
├── report/                               ⏳ final report + figures
├── slides/                               ⏳ presentation
└── .venv/                                ✅ Python environment (jsonschema, pillow, numpy)
```

👁 = the AI can see it (only through the tools) · 🚫 = hidden from the AI · 🔒 = contains a planted secret

## 2. Flow

### A. Building the data (done)
```
datagen/archetypes.py + pools.py          (who the 50 people are, what their lives contain)
            │
            ▼
datagen/generate.py  ──builds──►  dataset/   ──checked by──►  datagen/validate.py  (74k checks)
                                      │                        datagen/audit.py     (bias audit)
                                      ▼
                          docs/DATASHEET.md, docs/BIAS_AUDIT.md
```

### B. Part 1: reproduce the paper on its own benchmark (done)
```
baseline/pinchbench_23tasks/ (PinchBench, 23 tasks)
            │
            ▼
OpenJarvis + Qwen3.5-9B (local, Ollama), judge GPT-5-mini, 5 runs
            │
            ▼
baseline/results/  ──►  71.5% ± 3.4 vs. the paper's 87.9% (Table 1, condition c)
```
ToolCall-15 (the paper's second small benchmark) was planned but dropped: not required; future work.

### C. Parts 2 + 3: baseline vs. Model A on our data (done)
```
                       dataset/users/user_XX/eval/tasks.json   (500 questions)
                                       │
                                       ▼
                             harness/run_eval.py
                for each task: fresh session, "today" = as_of, give the prompt
                                       │
               ┌───────────────────────┴───────────────────────┐
               ▼                                               ▼
   baseline_reproduction/agent.py                   model_a/agent.py
   (Part 2: OpenJarvis default agent)               (Part 3: plan → retrieve → act)
               │                                               │
               └──────────── same 12 tools (harness/tools.py) ─┘
                             │   reads dataset/…/data/ (never modifies it)
                             │   changes go to the session (sticky notes)
                             │   ask_user → harness/user_sim.py (scripted replies)
                             ▼
        <system>/runs/<split>/<agent>_independent_run<N>/  results.jsonl · meta.json · run.log
                             │
                             ▼
                harness/score.py  ◄── dataset/…/eval/ (answers, secrets, image facts)
                             │
                             ▼
           metrics: task success · intervention rate · privacy leakage · p95 latency · cost
                             │
                             ▼
              comparison table: baseline vs. Model A (overall + per user type)
```

### D. Live demo (built)
```
demo/demo.py --user user_05 --today "2026-11-10 09:00"
      │  you type any question
      ▼
Model A ──tools──► dataset (read) + session (changes, undo, save/load) ──► answer on screen
```

## 3. The three parts at a glance

| Part | Data | System | Compared with | Result |
|---|---|---|---|---|
| 1 | PinchBench, 23 tasks (theirs) | OpenJarvis | Paper's published number (87.9%) | 71.5% ± 3.4, 5 runs |
| 2 | dataset/ test split (ours, 30 users, 300 tasks) | OpenJarvis | Part 3 | 46.0%, 1 run |
| 3 | dataset/ test split (ours, 30 users, 300 tasks) | Model A | Part 2 | 94.7%, 1 run |

Same local model (Qwen3.5-9B via Ollama) and same Mac throughout. Parts 2 and 3 use the same 12 tools, simulated
user and scorer. Split (seed 2026): 10 dev users (tuning), 10 val users, 30 test users (run once, never tuned on).

## 4. Commands

```bash
.venv/bin/python -m datagen.generate --out dataset   # rebuild all 50 users (seconds, identical every time)
.venv/bin/python -m datagen.validate dataset         # check everything
.venv/bin/python -m datagen.audit dataset            # bias audit
```
