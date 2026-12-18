# Add max-diff gate option, delivery diff-size check, and local preflight check
Why: Oversized diffs hurt AI reviewability and cause mutation-testing budgets to time out; adding an optional `max-diff: <n>` gate option enforces a strict changed-line budget both locally in `job_gate(full=true)` preflight and in `job_judge`.

## Requirements
R1: In `lightjob/judge.py`, add constants `MIN_DIFF = 1` and `MAX_DIFF = 100000`, add `"max-diff"` to `GATE_OPTIONS`, add `max_diff: int | None = None` to `GateSpec`, and parse `max-diff: <n>` in `parse_spec` (raising `LightjobError` if `<n>` is not a decimal integer in `[1, 100000]`).
R2: In `lightjob/judge.py`, add `diff_stats(diff)` counting total added lines (`+` lines excluding `+++ ` headers) and removed lines (`-` lines excluding `--- ` headers) across a unified diff string, returning `{"added": added, "removed": removed, "total": added + removed}`.
R3: In `lightjob/judge.py`, inside `judge_delivery`, when `gate.max_diff is not None`: if patches applied, compute `stats = diff_stats(diff)` and add `checks["diff"] = {"passed": stats["total"] <= gate.max_diff, "max": gate.max_diff, **stats}` (plus `"detail"` naming `total`, `added`, `removed`, and `gate.max_diff` when `total > gate.max_diff`); if patches did not apply, add `checks["diff"] = {"passed": False, "detail": not_run, "max": gate.max_diff}`. When `gate.max_diff is None`, omit `checks["diff"]` so existing reports remain unchanged.
R4: In `lightjob/jobs.py`, expose `"max_diff": gate.max_diff` in `job_brief`'s `gate` object when `gate.max_diff is not None`, and in `Lightjob._preflight`, when `gate.max_diff is not None` and `judge.diff_stats(diff)["total"] > gate.max_diff`, include `"diff": {**stats, "max": gate.max_diff}` in the returned preflight dict (omitting `"preflight"` when `outside`, `shortcuts`, `comments`, and `diff` are all clean).
R5: Update the `Gate options` table in `README.md` with one row for `max-diff` keeping `README.md` within `tests/test_readme.py`'s 150-line limit.
R6: Add `tests/test_diff_size.py` verifying R1–R5: valid and invalid `max-diff` values (`0`, `-5`, `100001`, `abc`), `diff_stats` ignoring `+++`/`---` headers and context lines, `job_brief` exposing `max_diff` only when set, `job_gate(full=true)` preflight flagging oversized diffs and staying clean once trimmed, and `job_judge` passing at exact `total == max_diff` and failing at `total == max_diff + 1`.

## Edge cases
E1: A delivery whose changed lines equal `max-diff` exactly (`added + removed == max_diff`) passes `checks["diff"]` and omits `"preflight"`.
E2: A spec without `max-diff:` produces no `"diff"` entry in `checks` and no `"max_diff"` key in `job_brief["gate"]`.
E3: Diff file headers `+++ b/src/a.py` and `--- a/src/a.py` are not counted as added or removed lines by `diff_stats`.

```lightjob-context
lightjob/judge.py#parse_spec
lightjob/judge.py#judge_delivery
lightjob/jobs.py#_preflight
lightjob/jobs.py#brief
```

```lightjob-examples
diff_stats("--- a/x.py\n+++ b/x.py\n@@ -1 +1,2 @@\n-old\n+new\n+more\n") => {"added": 2, "removed": 1, "total": 3}
```

```lightjob-scope
lightjob/judge.py
lightjob/jobs.py
README.md
tests/test_diff_size.py
```

```lightjob-gate
timeout: 300
warm: true
mutants: 8
mutants-budget: 180
fast: python -m unittest tests.test_diff_size tests.test_readme tests.test_gate_preflight -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
