# Compact job_status MCP responses to prevent output.txt token bloat

Why: `job_status()` without a job dumps all 500+ historical jobs (`71.6 KB` / ~`17.9k` tokens), and `job_status(job)` dumps full raw `reports/<n>.json` plus duplicated `job` fields (`12.4 KB`+ per job), causing MCP responses to spill into large `output.txt` files and burn tokens.

## Requirements

R1: In `lightjob/server.py`, add `STATUS_LIMIT = 20`, `STATUS_LIMIT_MAX = 500`, and `status_answer(status, limit=STATUS_LIMIT)`:
- When `"jobs" in status` and `"id" not in status` (list mode): if `len(status["jobs"]) > limit`, return `{"jobs": status["jobs"][-limit:], "total": len(status["jobs"]), "more": len(status["jobs"]) - limit}`; otherwise return `status` unchanged.
- When `"id" in status` (single-job mode): return a compacted dict via `compact(...)` preserving summary and state fields (`id`, `title`, `state`, `rounds`, `bounty`, `judging`, `last_fail_reason`, `closed_reason`, `questions`, `versions`, `notes`), compacting each report in `reports` with `judge_answer` (keeping `"delivery"` and `"judged"` when present, omitting `"path"` if absent in `r`), compacting each merge in `merges` to `{k: m[k] for k in ("attempt", "delivery", "merged", "head", "failed", "attempted") if k in m}`, and replacing the duplicated raw `"job"` sub-dict with concise fields when `"job"` is a dict (`"repo"`, `"commit"`, `"spec"` with `rel`/`sha256`, `"deliveries"` as `[{k: d[k] for k in ("n", "sha256", "delivered", "version") if k in d}]`, `"verdicts"`, and `"payment"`).
R2: In `lightjob/server.py`, add optional `"limit": {"type": "integer", "minimum": 1, "maximum": 500, "description": "Without job: newest N jobs to return (default 20)."}` to the `job_status` tool schema in `TOOLS`, validate `limit` in `call_tool` (raise `LightjobError` if `limit` is given together with `job`, or if `limit` is a bool, not an int, or outside `1..STATUS_LIMIT_MAX`), and return `status_answer(app.status(args.get("job")), limit=...)` for `job_status`.
R3: Add `tests/test_compact_status.py` covering R1, R2, and E1 through E4 without slowing down the test suite.

## Edge cases

E1: `job_status` with no jobs returns `{"jobs": []}` with no `"total"` or `"more"` keys; with 25 jobs and default `limit=20` it returns the newest 20 jobs plus `"total": 25` and `"more": 5`.
E2: Passing `limit=0`, `limit=501`, `limit=True`, or `limit=5` together with `job="1"` raises `LightjobError` (`isError: True` in `tool_result`).
E3: Single-job `status_answer` handles minimal dicts (such as mocked `{"id": "1", "state": "open"}` without `"job"` or `"reports"`) without raising `KeyError`.
E4: On a judged job with a multi-mutant report and a merge record, `len(dumps(status_answer(raw)))` is at least `50%` smaller than `len(dumps(raw))` while preserving `state`, `verdicts`, `reports[0]["checks"]`, `reports[0]["open_items"]`, and `merges[0]["head"]`.

```lightjob-context
lightjob/server.py#judge_answer
lightjob/server.py#brief_answer
lightjob/server.py#call_tool
lightjob/jobs.py#status
```

```lightjob-scope
lightjob/server.py
tests/test_compact_status.py
```

```lightjob-gate
timeout: 300
warm: true
mutants: 6
mutants-budget: 120
max-diff: 250
fast: python -m unittest tests.test_compact_status tests.test_server tests.test_readme tests.test_fast_prune tests.test_judge_background -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
