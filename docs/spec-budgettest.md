# The budget test in seconds, not half a minute
Why: one test takes 27.5 s of the 28.7 s suite because it pins a 10 s sleep and a 15 s mutation check.

## Requirements
R1: `MutantsOverBudgetTests` checks the same behaviours (budget stop, `not_run`, no open items for `not_run`, coverage over budget) with times scaled down: a budget of at most 2 s and sleeps of at most 3 s. Its assertions may change only in those time values.
R2: The whole suite stays green and runs in under 12 s wall on this machine; the worker reports three runs.
R3: No other test changes its assertions.

```lightjob-context
tests/test_mutants.py#MutantsOverBudgetTests
```

```lightjob-scope
tests/**
```

```lightjob-gate
warm: true
mutants: off
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
