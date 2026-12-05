# Part 2: OpenJarvis baseline on our dataset

Part 1 (OpenJarvis reproduced on PinchBench, 71.5% over 5 runs) is in `../baseline/`.
This folder runs the same OpenJarvis agent on **our** dataset, so that Model A can be compared with it
on the same tasks, tools, simulated user and scorer.

## What runs

- **Agent:** OpenJarvis v1.0.0 `native_openhands` (commit `e97088f`), the same agent as Part 1. It is built
  the way OpenJarvis's orchestrator builds it. OpenJarvis's source and system prompt are not edited.
- **Settings:** the same as Part 1 (`baseline/config/condition_c.toml`):
  - temperature 0.6
  - max tokens 8192
  - 10 turns
  - Ollama `qwen3.5:9b`
- **Tools:**
  - our 12 harness tools, wrapped as OpenJarvis tools;
  - OpenJarvis's offline tools `think`, `calculator` and `code_interpreter` (its prompt tells the model it can
    write Python).
  - Web, shell, browser, HTTP and raw file tools are left out, because they would bypass the sandbox.
- **Context:** today's date, the user's name, role, city, time zone and email, prepended to the first message.
  Model A gets the same facts.
- **Follow-ups** ("undo that") continue the same conversation.
- **No tuning.** Only plumbing bugs were fixed. The agent's behaviour was not changed to raise or lower its score.

## Known limitations

- OpenJarvis messages are text only, so photos returned by `files.read` (receipts, flyers) are not shown to the model.
- Temperature 0.6 (OpenJarvis's setting) makes results vary between runs. Model A uses temperature 0.

## Run

The harness runs with OpenJarvis's Python environment, because the agent imports OpenJarvis. The scorer runs
with the project environment.

```bash
caffeinate -i baseline/OpenJarvis/.venv/bin/python -m harness.run_eval --agent openjarvis --split test --run 1
.venv/bin/python -m harness.score baseline_reproduction/runs/test/openjarvis-qwen3.5-9b_independent_run1
```

## Files

| File | What it is |
|---|---|
| `agent.py` | Adapter: our tools → OpenJarvis tools; builds and runs the OpenJarvis agent |
| `runs/test/openjarvis-qwen3.5-9b_independent_run1/` | Test run (30 users × 10 tasks): `score.txt` (metrics, 46.0%), `run.log`, `results.jsonl`, `scores.json`, `meta.json` |
