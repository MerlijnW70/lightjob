# Compact job_resume responses and prune missing drafts

Why: Unfiltered `job_resume` responses grow past MCP inline limits when many unfinished jobs or drafts accumulate, and `job_prune` currently leaves stale draft files whose spec files no longer exist on disk.

## Requirements

R1: In `lightjob/server.py`, define `RESUME_LIMIT = 20` and `RESUME_LIMIT_MAX = 500`, and add optional `"limit": {"type": "integer", "minimum": 1, "maximum": 500, "description": "Without job: newest N jobs and drafts to return (default 20)."}` to the `job_resume` tool schema in `TOOLS`. Update `test_the_tool_schema_has_no_required_argument` in `tests/test_resume.py` to expect `["job", "limit", "repo"]`.
R2: In `lightjob/server.py`, add `resume_answer(result, limit=RESUME_LIMIT)`. When `"jobs"` is not in `result`, return `result` unchanged. When `"jobs"` is in `result` and `len(result["jobs"]) <= limit` and `len(result["drafts"]) <= limit`, return `result` unchanged. Otherwise return a copy where, if `len(result["jobs"]) > limit`, `"jobs"` is `result["jobs"][-limit:]` with `"total_jobs": len(result["jobs"])` and `"more_jobs": len(result["jobs"]) - limit`, and if `len(result["drafts"]) > limit`, `"drafts"` is `result["drafts"][-limit:]` with `"total_drafts": len(result["drafts"])` and `"more_drafts": len(result["drafts"]) - limit`.
R3: In `call_tool` for `job_resume`, validate `limit` when present: if `job` is also given, raise `LightjobError("limit cannot be combined with job")`; if `limit` is a `bool`, not an `int`, or outside `1..RESUME_LIMIT_MAX`, raise `LightjobError(f"limit must be an integer from 1 to {RESUME_LIMIT_MAX}, got {limit!r}")`. Return `resume_answer(app.resume(args.get("job"), args.get("repo")), limit=limit)` using `RESUME_LIMIT` when `limit` is omitted.
R4: In `Lightjob.prune` in `lightjob/jobs.py`, when `remaining == 0` and `(self.store.root / "drafts").is_dir()`, scan `sorted((self.store.root / "drafts").glob("*.json"))`. Skip files whose JSON parsing raises `ValueError` or whose parsed dict lacks `"repo"` or `"rel"`. For each draft where `not (Path(draft["repo"]) / draft["rel"]).is_file()`, unlink the file when `not dry_run` (on `OSError as exc`, append `{"job": "draft", "path": str(path), "error": str(exc)}` to `errors` and do not increment the missing-draft count), and otherwise increment the missing-draft count. When the missing-draft count is greater than `0`, set `result["drafts"] = pruned_drafts`; when it is `0`, omit `"drafts"` from `result`.
R5: In `prune_text` in `lightjob/server.py`, read `drafts = result.get("drafts", 0)`. Return `f"lightjob: nothing to prune (state {app.store.root}).\n", False` only when `dirs == 0 and drafts == 0 and not errors`. When `drafts > 0`, insert `f", {drafts} missing draft(s)"` after `f"{result['bytes']} bytes"` before `f" (state {app.store.root})."` in the summary line.
R6: Add `tests/test_compact_resume_prune.py` covering R1 through R5 and E1 through E6.

## Edge cases

E1: `job_resume` with `limit=0`, `limit=-1`, `limit=501`, `limit=True`, `limit=False`, or `limit="5"` returns `isError: True`.
E2: `job_resume` with both `job` and `limit` returns `isError: True`.
E3: `job_resume` with `repo` and `limit` applies `limit` to the repo-filtered jobs and drafts.
E4: `Lightjob.prune()` with no `drafts` directory, or with only drafts whose spec files still exist, omits `"drafts"` from the returned dict and does not create a `drafts` directory.
E5: `Lightjob.prune()` leaves corrupt non-JSON files in `drafts/` untouched and does not raise.
E6: `Lightjob.prune(dry_run=True)` reports `"drafts": N` for `N > 0` missing drafts without deleting the draft JSON files on disk.

```lightjob-context
lightjob/server.py:238-295
lightjob/server.py#status_answer
lightjob/server.py#call_tool
lightjob/server.py#prune_text
lightjob/jobs.py#drafts
lightjob/jobs.py#prune
tests/test_resume.py:292-309
```

```lightjob-scope
lightjob/server.py
lightjob/jobs.py
tests/test_resume.py
tests/test_compact_resume_prune.py
```

```lightjob-gate
timeout: 300
warm: true
mutants: 6
mutants-budget: 120
max-diff: 260
fast: python -m unittest tests.test_compact_resume_prune tests.test_resume tests.test_prune_cli tests.test_drafts_pause tests.test_fast_prune -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
