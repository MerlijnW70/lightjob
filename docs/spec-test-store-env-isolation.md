# Isolate anonymous git environment in test_store.py from ParallelSuite threads
Why: `test_store.py` runs inside `ParallelSuite` (16 concurrent threads) and uses `mock.patch.dict(os.environ, anonymous, clear=True)` with `GIT_CONFIG_NOSYSTEM=1` and `user.useConfigOnly=true`, which temporarily poisons `os.environ` for sibling test threads running `git` on Windows (disabling `core.autocrlf` and git identity mid-flight).

## Requirements
R1: In `tests/test_store.py`, update `test_undo_aborts_an_am_on_a_machine_without_a_git_identity` so it never mutates process-wide `os.environ`. Instead, invoke `lightjob.judge.undo_failed(["am", "--quiet", str(patch)], repo)` inside a child Python process (`subprocess.run([sys.executable, "-c", ...], env=anonymous, ...)`) with `PYTHONPATH` including the repository root (`str(Path(__file__).resolve().parents[1])`), asserting exit code `0`, `.git/rebase-apply` removed, and `a.txt` restored to `"other\n"`.
R2: Keep all existing assertions and tests in `tests/test_store.py` intact and passing.

## Edge cases
E1: Running `tests.test_store` alongside `tests.test_warm_cleanup`, `tests.test_evidence_deliver`, and `tests.test_holdout_and_escalation` under `ParallelSuite` repeats 3 times with 0 errors and 0 failures.

```lightjob-context
tests/test_store.py:185-213
```

```lightjob-scope
tests/test_store.py
```

```lightjob-gate
timeout: 300
warm: true
mutants: off
fast: python -m unittest tests.test_store -q
python -m compileall -q lightjob tests
repeat: 3
python -m unittest tests.test_store tests.test_warm_cleanup tests.test_evidence_deliver tests.test_holdout_and_escalation -q
```
