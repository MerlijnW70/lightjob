# Fix verdict enforcement, fast-skip mutants, symlink safety, locking, and judge/server robustness

Why: `job_verdict(pass=True)` ignores failed `diff` and `mutants` checks, `judge_delivery` wastes time running mutation testing when `scope` or `gate` already failed, `job_deliver` follows symlinks into deliveries, concurrent store writes lack locking, `judge_start` has a status-file startup race, `job_prune(clones=True)` can delete a clone shared with an active job, and `evidence_images`/`server.handle`/`diff_stats`/`kill_tree`/`repeat_check` have edge-case bugs.

## Requirements

R1: In `lightjob/jobs.py`, refuse `verdict(pass=True)` when `checks["diff"]` or `checks["mutants"]` failed (add `"diff"` and `"mutants"` to the failing check tuple in `verdict`).
R2: In `lightjob/judge.py`, in `judge_delivery`, when `gate.mutants is not None` and either `checks["scope"]["passed"]` or `checks["gate"]["passed"]` is `False`, skip running `cargo_check` and `mutation_check` and record `checks["mutants"] = {"passed": True, "skipped": "scope or gate failed", "n": gate.mutants, "made": 0}` so failing rounds finish without running coverage or `cargo-mutants`; update `test_failing_baseline_skips_the_check` in `tests/test_mutants.py` and `test_pytest_failing_baseline_skips` in `tests/test_mutants_pytest.py` to test both the fast skip in `judge_delivery` and `mutation_check` directly for `"baseline failing"`.
R3: In `lightjob/jobs.py`, reject any symlink inside the delivery `dir` in `_deliver_dir` or inside `evidence` in `deliver_clone` with a `LightjobError` before calling `shutil.copytree`.
R4: In `lightjob/store.py` and `lightjob/jobs.py`, add a lightweight cross-process context-manager lock `Store.lock(name="state")` using an atomic `O_CREAT | O_EXCL` lockfile under `self.root` with retry and stale-lock recovery (over `60` seconds old), and hold it around `post` ID allocation+save, `pay` ledger+job save, and `_gate_folder` creation; in `judge_start`, write initial `{"started": started}` to `status_path` before spawning the child process, update `pid` after spawn, and use `status.get("started", 0)` in `judging`, `judge_wait`, `resume_judging`, and `next_action`.
R5: In `lightjob/jobs.py`, in `prune(clones=True)`, collect normalized `clone.json` paths of all unfinished jobs (including paused jobs and paid jobs with `merge_due=True`) and refuse to delete any clone path referenced by an unfinished job.
R6: In `lightjob/judge.py` and `lightjob/server.py`: normalize `\` to `/` in `parse_evidence` paths; in `server.evidence_images`, skip any image file that does not exist, has size `0`, or exceeds `judge.EVIDENCE_LIMIT`; in `server.handle`, return JSON-RPC error `-32602` (`"invalid params"`) when `"params"` is present and not a `dict` (or `None`); in `judge.kill_tree`, catch `ProcessLookupError` on POSIX; in `judge.repeat_check`, catch `OSError` per process during `finally` cleanup so every busy-loop worker is killed and closed; in `judge.diff_stats`, track unified diff hunks (`@@ -a,b +c,d @@`) so added `++ ` or removed `-- ` lines inside hunks are counted accurately.
R7: Add `tests/test_audit_core.py` covering R1 through R6 and E1 through E5.

## Edge cases

E1: `job_verdict(pass=True)` raises `LightjobError` naming `diff` when `max-diff` is exceeded, and naming `mutants` when `checks["mutants"]["passed"]` is `False`.
E2: A delivery directory containing a symlink (file or directory) is refused by `job_deliver` without copying the target into the state directory.
E3: `evidence_images` returns `[]` for an image file larger than `20 * 1024 * 1024` bytes or of size `0` instead of reading it into memory.
E4: `diff_stats` counts a removed SQL/markdown line starting with `-- ` (`--- comment` in unified diff) and an added `++ ` line (`+++ x` in unified diff) inside a hunk while ignoring `--- a/...` and `+++ b/...` headers outside hunks.
E5: `server.handle(app, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": []})` returns error code `-32602` without raising.

```lightjob-context
lightjob/store.py#Store
lightjob/jobs.py#verdict
lightjob/jobs.py#deliver_clone
lightjob/jobs.py#_deliver_dir
lightjob/jobs.py#judge_start
lightjob/jobs.py#judge_wait
lightjob/jobs.py#next_action
lightjob/jobs.py#prune
lightjob/jobs.py#post
lightjob/jobs.py#pay
lightjob/judge.py#judge_delivery
lightjob/judge.py#diff_stats
lightjob/judge.py#parse_evidence
lightjob/judge.py#kill_tree
lightjob/judge.py#repeat_check
lightjob/server.py#evidence_images
lightjob/server.py#handle
```

```lightjob-scope
lightjob/store.py
lightjob/jobs.py
lightjob/judge.py
lightjob/server.py
tests/test_mutants.py
tests/test_mutants_pytest.py
tests/test_audit_core.py
```

```lightjob-gate
timeout: 300
warm: true
mutants: 8
mutants-budget: 180
max-diff: 500
fast: python -m unittest tests.test_audit_core tests.test_diff_size tests.test_evidence tests.test_server tests.test_store tests.test_judge_background tests.test_prune_cli -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
