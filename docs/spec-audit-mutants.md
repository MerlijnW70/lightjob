# Fix Python mutant cache invalidation and pytest/harness edge cases

Why: `lightjob/mutants.py` caches mutant verdicts keyed only by source-file sha256, so adding or strengthening tests in a later round returns stale `survived` or `uncovered` cache hits; additionally, `pytest` mutation runs drop CLI flags from `argv`, run the full suite when `tests` is empty, write watchdog JSON non-atomically, and crash on corrupt cache/outcome JSON or inaccessible Windows drives.

## Requirements

R1: In `lightjob/mutants.py`, include a deterministic context hash in the cache key (computed once per `mutation_check` call from `runner`, `argv`, and the sorted relative paths and contents of the Python test files in `clone`) so that changing tests or test arguments invalidates cached verdicts while unchanged source and tests still get cache hits.
R2: In `lightjob/mutants.py`, handle corrupt `mutants.json` cache files in `mutation_check` (and in `lightjob/cargomutants.py` `cargo_check`) by catching `ValueError` on `read_json(cache_path)` and falling back to `{}`.
R3: In `lightjob/mutants.py`, guard `candidate.is_file()` and `with_exe.is_file()` in `resolve_python` against `OSError`, use `seconds.get(i, 0.0)` in `merge_coverage`, catch `ValueError` around `read_json(out)` in `run_harness` returning `outcome = None`, and when `ids` is empty in `parallel_cover`, return an empty coverage outcome immediately without spawning cover workers.
R4: In `lightjob/mutharness.py`, write watchdog timeout JSON atomically via a temporary file in the same directory and `os.replace` before calling `os._exit(3)`, and preserve non-target option flags from `request["argv"]` in `pytest_cover` (when `"tests" in request`) and `pytest_run`.
R5: Add `tests/test_audit_mutants.py` covering R1 through R4 and E1 through E4, keeping test execution fast.

## Edge cases

E1: In Round 1 a mutant survives and is cached; in Round 2 a stronger test is added to `tests/test_app.py` without changing `src/app.py`, and `mutation_check` invalidates the cache and reports the mutant as `killed`.
E2: A corrupt non-JSON `mutants.json` does not crash `mutation_check` or `cargo_check`; it is treated as an empty cache and overwritten with valid JSON.
E3: When `pytest_listing` returns `0` tests, `parallel_cover` returns `tests: []`, `failed: []`, `hits: {}` with `groups: 0` without invoking `pytest` on the whole repository.
E4: When the gate command includes pytest flags such as `-o addopts=` or `-c custom.ini`, `pytest_cover` and `pytest_run` forward those option flags alongside the selected test nodeids.

```lightjob-context
lightjob/mutants.py#mutation_check
lightjob/mutants.py#resolve_python
lightjob/mutants.py#run_harness
lightjob/mutants.py#parallel_cover
lightjob/mutants.py#merge_coverage
lightjob/mutharness.py#pytest_cover
lightjob/mutharness.py#pytest_run
lightjob/mutharness.py#WatchedResult
lightjob/cargomutants.py#cargo_check
```

```lightjob-scope
lightjob/mutants.py
lightjob/mutharness.py
lightjob/cargomutants.py
tests/test_audit_mutants.py
```

```lightjob-gate
timeout: 300
warm: true
mutants: 8
mutants-budget: 180
max-diff: 400
fast: python -m unittest tests.test_audit_mutants tests.test_mutants tests.test_mutants_pytest tests.test_mutants_venv tests.test_cargo_mutants -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
