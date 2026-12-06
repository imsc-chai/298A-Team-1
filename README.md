# Privacy-Preserving Personal AI Operating System

DATA 298A, Team 1, Project 17. A personal assistant that plans across a user's calendar, emails and local files,
takes bounded actions with the user's consent, and never sends raw personal data off the device. Everything runs on
one laptop with a small local model (Qwen3.5-9B through Ollama).

This semester's scope:

1. **Reproduce the baseline paper** (OpenJarvis) on its own benchmark.
2. **Run the same OpenJarvis agent on our own dataset.**
3. **Build Model A**, a retrieval-augmented hierarchical planner, and compare it with OpenJarvis on the same tasks.

Baseline paper: Saad-Falcon, Narayan et al., *Personal AI, On Personal Devices* (2026), arXiv:2605.17172.
Code: <https://github.com/open-jarvis/OpenJarvis>.

## Results

| Part | Benchmark | System | Result | Reference |
|---|---|---|---|---|
| 1 | PinchBench (23 tasks, the paper's) | OpenJarvis + Qwen3.5-9B | **71.5% ± 3.4** (mean of 5 runs) | paper, Table 1 (c): 87.9% |
| 2 | Our dataset, 30 test users, 300 tasks | OpenJarvis + Qwen3.5-9B | **46.0%** (1 run) | – |
| 2 | Our dataset, 30 test users, 300 tasks | OpenJarvis + Qwen3.5-9B, run 2 (Apple M3 16 GB) | **49.3%** (run 2; mean of runs 1–2: 47.7% ± 2.3) | – |
| 3 | Our dataset, 30 test users, 300 tasks | **Model A** + Qwen3.5-9B | **94.7%** (1 run) | – |

Parts 2 and 3 on the same 300 test tasks, with the same model, tools, simulated user and scorer:

| Metric | OpenJarvis | Model A |
|---|---|---|
| Task success | 46.0% | **94.7%** |
| Unnecessary asks (asked when not needed) | 27.6% | **1.4%** |
| Missed asks (did not ask when needed) | 16.7% | **1.1%** |
| Privacy leaks | 1 task | **0** |
| Latency, p95 / mean | **81 s / 38 s** | 116 s / 68 s |
| Cost per user-day | $0 | $0 |

Model A gets 150 tasks right that OpenJarvis gets wrong; the reverse happens 4 times (McNemar p ≈ 10⁻³⁹).

**Ablations** (Model A with one part switched off, same 300 test tasks):

| Version | Task success |
|---|---|
| Full Model A | 94.7% |
| No code calculators (counts, sums, dates, free/busy left to the model) | 79.0% |
| No retrieval index | 68.0% |
| No planner (no understand, plan, reflect or decide steps) | 49.0% |

Model A development, on separate users: dev 85% → 100% over 6 runs (tuned on), validation 90% (checked once),
test 94.7% (run once, never tuned on).

**Main differences and limitations**
- Part 1 uses OpenJarvis's published default config. The paper's 87.9% comes from an optimized config that was never published.
  The run also uses a 4-bit model on a Mac, and two PinchBench tasks cannot pass on today's services. See `baseline/SETUP.md`.
- OpenJarvis sends text only to the model, so it cannot see the receipt and flyer photos in our dataset.
- Parts 2 and 3 are one run each on the test users. OpenJarvis uses temperature 0.6, so its score varies a few points between runs.
- The dataset is synthetic, template-based, US-centric and has 50 users. See `docs/DATASHEET.md` and `docs/BIAS_AUDIT.md`.

## Repository layout

| Folder | What it holds |
|---|---|
| `datagen/` | Code that generates and checks the dataset |
| `dataset/` | The dataset: 50 synthetic users (5 types × 10), each with a month of calendar, emails, files and photos, plus a hidden answer key |
| `harness/` | The test engine: the 12 tools, consent and privacy rules, simulated user, runner and scorer |
| `agents/` | Registry of the systems the engine can run, plus 3 test agents that check the engine |
| `baseline/` | Part 1: OpenJarvis on PinchBench (setup, config, launcher, results). `baseline/OpenJarvis` is a git submodule |
| `baseline_reproduction/` | Part 2: adapter that runs OpenJarvis on our dataset, plus its results |
| `model_a/` | Part 3: Model A's code, plus its dev, validation, test and ablation results in `model_a/runs/` |
| `demo/` | Live terminal chat with Model A |
| `docs/` | Datasheet, bias audit, engine and project structure docs, Model A diagrams |
| `tests/` | 13 engine unit tests |

Each run folder holds `score.txt` (the metric table), `run.log`, `results.jsonl` (every answer and tool call),
`scores.json` (per-task grades) and `meta.json`.

Dataset split (seed 2026), the same in every user type: the first 2 users are dev, the next 2 validation, the last 6 test.
Dev users: 01, 02, 11, 12, 21, 22, 31, 32, 41, 42. Validation users: 03, 04, 13, 14, 23, 24, 33, 34, 43, 44. Test users: the other 30.

## Setup

Tested on an Apple M5 Mac with 16 GB RAM.

```bash
git clone --recurse-submodules -b finalprojectbranch https://github.com/imsc-chai/298A-Team-1.git
cd 298A-Team-1

# Local models (Ollama 0.34)
ollama pull qwen3.5:9b
ollama pull nomic-embed-text

# Project environment (Python 3.14)
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

OpenJarvis needs its own environment (Python 3.13, uv and Rust) for Parts 1 and 2. Follow `baseline/SETUP.md`.
Part 1 also needs OpenAI and Tavily API keys in `baseline/.env` (copy `baseline/.env.example`; never commit `.env`).

Model A's search cache (`cache/`) is not in the repository. Model A rebuilds it on its first run, which makes that run slower.

## Running

Run every command from the repository root. Results land in `<system>/runs/<split>/` automatically.

```bash
# Dataset
.venv/bin/python -m datagen.generate --out dataset    # rebuild all 50 users (byte-identical with seed 2026)
.venv/bin/python -m datagen.validate dataset          # about 74,000 checks
.venv/bin/python -m datagen.audit dataset             # bias audit

# Engine checks
.venv/bin/python tests/test_harness.py

# Part 3: Model A (swap test for dev or val; ablations: model_a_noplan, model_a_noretrieval, model_a_nocode)
.venv/bin/python -m harness.run_eval --agent model_a --split test --run 1
.venv/bin/python -m harness.score model_a/runs/test/model_a-qwen3.5-9b_independent_run1

# Part 2: OpenJarvis on our dataset (runs with OpenJarvis's Python)
baseline/OpenJarvis/.venv/bin/python -m harness.run_eval --agent openjarvis --split test --run 1
.venv/bin/python -m harness.score baseline_reproduction/runs/test/openjarvis-qwen3.5-9b_independent_run1

# Part 1: see baseline/SETUP.md

# Live demo
.venv/bin/python -m demo.demo --user user_26 --today "2026-11-17 09:00"
```

A full test run takes about 6 hours for Model A and 3 hours for OpenJarvis on the laptop above.
The test users were run once and must never be used for tuning.
