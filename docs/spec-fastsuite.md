# The test suite under 30 s
Why: the gate takes 150 s and grows with each job; a fast suite keeps iteration fast and lets the mutation check run within its budget.

## Requirements
R1: `python -m unittest discover -s tests -q` finishes in under 30 s wall on this machine, from a warm Python. The worker reports the wall time of three runs.
R2: No test is removed, skipped or weakened. Every `def test_` that exists at the commit still exists with the same name and the same assertions; new tests may be added.
R3: Shared work moves into fixtures built once per class or module (`setUpClass`, `setUpModule`) or into a cached template repository copied per test, as long as tests stay independent: each test still sees a fresh job store and a fresh copy of what it changes.
R4: Tests that need a gate command use the cheapest command that proves the behaviour (for example `python -c "pass"`), not a full unittest run, unless the behaviour under test is the run itself.
R5: Library code changes only where a test needs a seam, such as a parameter to pass a template path; behaviour of the tools is unchanged.

## Edge cases
E1: tests run in any order and alone (`python -m unittest tests.test_lightjob.WarmTests`) with the same result.

```lightjob-context
tests/test_lightjob.py:1-116
```

```lightjob-scope
tests/**
lightjob/**
```

```lightjob-gate
warm: true
mutants: off
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
