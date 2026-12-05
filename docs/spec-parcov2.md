# Parallel coverage run in the mutation check (scope with bench)
Why: the coverage run executes every test one after another (62 s here), so the 60 s budget is spent before any mutant runs.

## Requirements
R1: The coverage run splits the collected test ids into `os.cpu_count()` groups (at most the number of tests) and runs each group in its own process at the same time, each recording coverage as today; the per-test results are merged before mutants are chosen.
R2: Merged coverage equals that of a sequential run: the same test ids execute the same added lines, and per-test times are each test's own time.
R3: A bench test in `bench/` (run by hand) shows that on this repository `job_judge` of a delivery that adds Python lines covered by tests runs its default 3 mutants within the 60 s budget: `not_run` is 0. A test measures the coverage run's wall time and prints it.
R5: The suite in `tests/` stays under 12 s, with 20 consecutive green runs reported; template repositories are never written by two builds.
R4: A failing test in any group gives `baseline failing` as before.

## Edge cases
E1: fewer tests than CPUs → one test per process.

```lightjob-context
lightjob/mutharness.py#collect
lightjob/mutants.py#mutation_check
```

```lightjob-scope
lightjob/**
tests/**
bench/**
```

```lightjob-gate
warm: true
fast: python -m unittest tests.test_mutants -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
