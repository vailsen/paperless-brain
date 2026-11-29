"""Model benchmark: the same questions to every model, scored in code.

`store` (cases, snapshots, runs, results), `score` (deterministic scoring),
`runner` (one headless chat turn per case), `testset` (the shipped synthetic
English set). Page: `app_ui/pages/benchmark.py`; admin section in
`app_ui/pages/admin.py`. Rationale: CLAUDE.md "Model benchmark".
"""
