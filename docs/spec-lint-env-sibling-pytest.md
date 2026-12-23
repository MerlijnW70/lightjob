# Refuse broken env and sibling lines at posting, and know pytest gates in lint

Why: a malformed `lightjob-env` line and a sibling that does not exist pass `job_lint` and `job_post` and only fail in `job_brief`, `job_gate` or `job_judge`; and `job_lint` calls every test of a pytest gate untested.

## Requirements

R1: `spec_faults` in `lightjob/lint.py` also reports the error of `judge.parse_env`, so `job_lint` gives an `invalid` warning and `job_post` and `job_answer` refuse the spec.
R2: When `judge.parse_spec` accepts the text, `spec_faults` also reports each `sibling` whose path, taken relative to the repository when it is not absolute, is not a directory, with `sibling <name>: <path> is not a directory`, and each whose commit does not resolve there, with `sibling <name>: commit '<commit>' does not exist in <path>`. These are the texts `prepare_siblings` in `lightjob/judge.py` raises, which does not change.
R3: A new function `pytest_runs(tokens, path)` in `lightjob/lint.py` is true when `tokens` run pytest, as `<python> -m pytest <args>` or as a program whose file name is `pytest` or `pytest.exe`, and `args` select `path`. With no positional argument every test file is selected; otherwise a positional argument selects `path` when it is that file, a parent folder of it, `.`, or a node id `<file>::<name>` of it. A `./` prefix and backslashes are accepted. The word after an option of `mutharness.PYTEST_VALUE_FLAGS` is not positional.
R4: `runs` uses `pytest_runs` besides `unittest_runs` for a `.py` path, so `untested` and `pinned` warnings treat a pytest gate as they treat a unittest gate. `unittest_runs` does not change.
R5: Add `tests/test_lint_gate_checks.py` with a test for each of R1 to R4 and E1 to E4. No assertion of an existing test is removed or loosened. In `tests/test_lightjob.py` only the way `MalformedEnvTests` makes its job changes: it posts a valid spec, commits the malformed one and stores that version in the job, so judging a job posted before this change stays tested.

## Edge cases

E1: A spec with the env line `BAD-NAME=1` gives one `invalid` warning that names the line, and `job_post` refuses it.
E2: A spec with `sibling: other=../nope@main` gives one `invalid` warning, and a spec whose sibling exists at that commit gives none.
E3: A spec whose gate block does not parse reports that fault 1 time, not 2 times.
E4: `pytest_runs("pytest -k tests src".split(), "tests/test_a.py")` is false, and `pytest_runs("python -m pytest -q tests".split(), "tests/test_a.py")` is true.

```lightjob-context
lightjob/lint.py#spec_faults
lightjob/lint.py#runs
lightjob/lint.py#unittest_runs
lightjob/lint.py#fault_line
lightjob/judge.py#parse_env
lightjob/judge.py#prepare_siblings
lightjob/mutharness.py:12-19
```

```lightjob-scope
lightjob/lint.py
tests/test_lint_gate_checks.py
tests/test_lightjob.py
```

```lightjob-gate
timeout: 600
warm: true
mutants: 8
mutants-budget: 180
max-diff: 300
fast: python -m unittest tests.test_lint_gate_checks tests.test_lint tests.test_lightjob -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
