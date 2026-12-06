# Run 2 environment

Second test run of the Part 2 baseline, made to measure run-to-run variation (temperature 0.6).
Code and settings are identical to run 1. Only the run index and the machine differ.

| | Run 2 |
|---|---|
| Machine | Apple M3, 16 GB, macOS 26.6.2 |
| Ollama | 0.40.21, server started with default settings (no flash attention or KV-cache flags) |
| Model | `qwen3.5:9b`, ID `56671c2ab938`, Q4_K_M, 6.6 GB |
| Context | 8192 tokens, set by OpenJarvis (`engine/ollama.py`, `num_ctx` default), so it is the same on every machine |
| Repo commit | `6dc17dd` (finalprojectbranch) |
| OpenJarvis | `e97088f`, not edited, Python 3.13.14 |
| Command | `caffeinate -i baseline/OpenJarvis/.venv/bin/python -m harness.run_eval --agent openjarvis --split test --run 2` |

Note on the model: in December 2026 the Ollama tag `qwen3.5:9b` pointed to a different build (nvfp4, 7.6 GB,
ID `d63f830f28d5`). Run 2 uses the Q4_K_M build (pulled as `qwen3.5:9b-q4_K_M`, copied locally to the name
`qwen3.5:9b`), which matches the Q4_K_M 6.6 GB file described in `baseline/SETUP.md`.
Run 1 did not record its model ID; confirm it was `56671c2ab938`.

Latency is machine-dependent: compare it within a machine, not across runs on different machines.
