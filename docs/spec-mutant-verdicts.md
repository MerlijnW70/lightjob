# Make mutant verdicts independent of start-up time and stale caches

Why: A test that asserts nothing gave 3 survivors, and the same test with an import of 2 s gave 3 killed, because the time limit of a mutant covers Python start-up and imports but is computed from test seconds alone; cached verdicts also outlive changes to the other files they depend on.

## Requirements

R1: In `lightjob/mutants.py`, `parallel_cover` adds `"startup"` to its result: the seconds of the `list` run plus, for each `cover` run, the seconds it spent outside its own tests (its seconds minus the sum of the seconds of its own tests) minus the seconds of the `list` run, counted as 0 when that is negative. A mutant process runs the fixtures of all its tests one after another, so the fixture time of every group counts. Results without a coverage outcome need no such key.
R2: In `mutation_check`, a mutant process is stopped only after `time_limit(tests, coverage) + 2 * startup + 5` seconds, or at the end of the budget when that comes first. The entry's `limit` stays `time_limit(tests, coverage)` rounded to 3 digits. A process stopped at the end of the budget before its own limit gets the verdict and reason it gets now.
R3: The time limit per test (`test_limits`) keeps deciding which hanging test kills a mutant. In `lightjob/mutharness.py`, `pytest_run` starts the clock of a test at its call phase, not at its setup, and stops it when the call phase ends, so fixture time never counts against `limits`.
R4: In `lightjob/mutants.py`, the cache key of a mutant also depends on the relative paths and contents of all Python files of the clone, found with the same folder rules as `test_context`. `test_context` itself returns what it returns now.
R5: In `lightjob/cargomutants.py`, `context_sha` covers the relative paths and contents of every `*.rs`, `Cargo.toml` and `Cargo.lock` file in the clone instead of only the root manifests and `tests/`, skipping folders whose name starts with a dot and each folder named `target` that has a `Cargo.toml` beside it. Another folder named `target`, such as `src/target`, is covered.
R6: In `lightjob/mutants.py`, `mutant_paths` leaves out every path for which `is_test_file` is true, so `src/test_a.py`, `src/a_test.py`, `test/a.py` and `conftest.py` are not mutated.
R7: In `lightjob/mutants.py`, `split_lines` ends a line at `\r\n`, at a lone `\r` and at `\n`, as Python does, and `file_mutants` does not raise on a file with lone `\r`. The line numbers in `wanted` count lines ended by `\n`, as git does; every Python line inside a wanted git line is wanted.
R8: Add `tests/test_mutant_verdicts.py` with a test for each of R1 to R7 and E1 to E7. No assertion of an existing test is removed or loosened.

## Edge cases

E1: A unittest module that sleeps 2 s at import and asserts nothing gives `survived` for its covered mutants, not `killed`.
E2: A pytest test that asserts nothing and uses a fixture that sleeps 2 s gives `survived` for its covered mutants.
E3: A mutant that makes a covered function loop forever is still `killed` with reason `timeout`.
E4: A mutant of `src/app.py` cached as `killed` is run again after only `src/helper.py` changed.
E5: `file_mutants("src/b.py", b"y = 1\rz = 2\r", {1})` returns mutants on Python lines 1 and 2.
E6: With a `list` run of 1 s and 3 `cover` runs that each spend 3 s outside their tests, `startup` is 7; with a fourth `cover` run that spends 0.5 s outside its tests it is still 7. A unit test with given run results is enough.
E7: The value of `context_sha` changes when `src/target/mod.rs` changes, and not when `target/debug/build/x.rs` or `fuzz/target/x.rs` beside `fuzz/Cargo.toml` changes.

```lightjob-context
lightjob/mutants.py#parallel_cover
lightjob/mutants.py#mutation_check
lightjob/mutants.py#time_limit
lightjob/mutants.py#test_limits
lightjob/mutants.py#test_context
lightjob/mutants.py#mutant_paths
lightjob/mutants.py#is_test_file
lightjob/mutants.py#split_lines
lightjob/mutants.py#file_mutants
lightjob/mutharness.py#pytest_run
lightjob/cargomutants.py#context_sha
lightjob/cargomutants.py#file_key
```

```lightjob-scope
lightjob/mutants.py
lightjob/mutharness.py
lightjob/cargomutants.py
tests/test_mutant_verdicts.py
```

```lightjob-gate
timeout: 600
warm: true
mutants: 8
mutants-budget: 180
max-diff: 450
fast: python -m unittest tests.test_mutant_verdicts tests.test_mutants tests.test_mutants_pytest tests.test_audit_mutants tests.test_cargo_mutants tests.test_parcover -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
