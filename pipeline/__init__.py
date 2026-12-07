"""Data pipeline for PersonalOS-Sandbox: ingest -> validate -> transform -> quality gates -> warehouse -> publish.

Run it once:      pipeline/.venv/bin/python -m pipeline.run
Run it on Prefect: pipeline/.venv/bin/python -m pipeline.flow --serve   (see pipeline/README.md)
"""
