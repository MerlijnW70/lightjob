# Local pre-flight checks in job_gate(full=true)
Why: Workers currently only learn about out-of-scope edits, forbidden comments/docstrings, or shortcut markers (`TODO`, skipped tests) during `job_judge` after `job_deliver`, causing avoidable failed rounds. Running those fast diff checks locally during `job_gate(full=true)` surfaces them before delivery while keeping clean gate responses unchanged.

## Requirements
R1: In `lightjob/jobs.py`, add `Lightjob._preflight(job, gate, clone, head)`. When `head == job["commit"]`, return `None`. Otherwise inspect `job["commit"]..HEAD` in `clone` using `judge.outside_scope`, `judge.shortcut_hits`, and (when `not gate.comments_allowed`) `judge.comment_hits`. When all three are empty, return `None`; otherwise return `{"outside": outside, "shortcuts": shortcuts, "comments": comments}`.
R2: In `Lightjob.gate(job_id, directory, full=False)`, when `full` is True, call `self._preflight(job, gate, clone, head)` and include `"preflight": found` in the returned dict only when `found is not None`. Fast gate responses (`full=False`) and clean full gate responses remain unchanged.
R3: Add tests in `tests/test_gate_preflight.py` verifying R1 and R2:
- Clean committed changes in scope with no comments/shortcuts produce no `"preflight"` key.
- Changes at base commit (`head == job["commit"]`) produce no `"preflight"` key.
- Committed changes touching a path outside `lightjob-scope`, adding a Python comment when `comments_allowed` is False, and adding a `TODO` shortcut populate `"preflight"` with exact `outside`, `comments`, and `shortcuts`.
- When `comments: allowed` is set in the gate, added comments do not trigger `"preflight"`.
- Fast gate (`full=False`) never includes `"preflight"`.

## Edge cases
E1: A delivery that fixes the out-of-scope file, comment, and shortcut in a follow-up commit causes the next `job_gate(full=true)` to omit `"preflight"`.

```lightjob-context
lightjob/jobs.py#gate
lightjob/judge.py#outside_scope
lightjob/judge.py#shortcut_hits
lightjob/judge.py#comment_hits
```

```lightjob-scope
lightjob/jobs.py
tests/test_gate_preflight.py
```

```lightjob-gate
timeout: 900
warm: true
fast: python -m unittest tests.test_gate_preflight tests.test_fastgate tests.test_deliver_clone -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
