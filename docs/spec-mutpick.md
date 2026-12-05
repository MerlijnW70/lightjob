# Mutants only where tests can reach
Why: on job 16 all 3 default mutants fell on bench/ lines that the gate never runs, so the check said nothing about the real code.

## Requirements
R1: Mutants are chosen only from added lines that the coverage run saw executed by at least one test. Added lines in files no test executes at all are skipped and counted in `checks.mutants.skipped_files` (a list of paths); they give no open item.
R2: Added lines in a file that tests do execute, but that no test executes themselves, still count as `uncovered` and stay open items, as today.
R3: The fixed order (file, line, operator) is kept among the eligible lines.
R4: Tests cover a delivery adding lines to `bench/x.py` (never imported) and to a covered module: mutants land only in the covered module, and `skipped_files` lists `bench/x.py`.

```lightjob-context
lightjob/mutants.py#mutation_check
```

```lightjob-scope
lightjob/**
tests/**
```

```lightjob-gate
warm: true
fast: python -m unittest tests.test_mutants -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
