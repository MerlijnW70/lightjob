# Mutation check: 3 mutants by default, a hard 60 s budget
Why: the default check took 134 s on job 9 and stopped nothing; its value is the rule the worker reads.

## Requirements
R1: The default mutant count without a `mutants:` line is 3. `mutants: <n>` and `mutants: off` keep working.
R2: The whole mutation check, including its coverage run, stops after 60 s of wall time. A gate line `mutants-budget: <s>` (1 to 600) sets another budget; any other value is refused naming the line.
R3: Mutants not finished within the budget count as `not_run`. They do not become open items and do not block a pass. `checks.mutants` gains `not_run` and `budget`.
R4: A coverage run that does not finish within the budget gives `checks.mutants` with every mutant `not_run` and `reason: "budget"`.
R5: The rule text about mutation in `job_brief` stays unchanged.
R6: Tests cover R1-R4 with a test whose run is longer than a small budget, and show that `not_run` mutants give no open item.

## Edge cases
E1: budget reached after some mutants finished → their verdicts count, the rest are `not_run`.

```lightjob-context
lightjob/mutants.py#mutation_check
```

```lightjob-scope
lightjob/**
tests/**
```

```lightjob-gate
warm: true
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
