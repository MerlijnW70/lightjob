# Fast mutation check of added Python lines in job_judge
Why: the judge must see whether the worker's tests really pin the new code, in seconds, not minutes.

## Requirements
R1: A gate line `mutants: <n>` (n from 1 to 100) turns on the check. Without it, nothing changes.
R2: Mutants are made only on added lines of `.py` files outside `tests/`, from the AST:
- comparison operator swaps (`<`↔`<=`, `>`↔`>=`, `==`↔`!=`);
- `and`↔`or`;
- `not x`→`x`;
- `True`↔`False`;
- an integer constant `k`→`k+1`;
- `return <expr>`→`return None`;
- deleting a statement line that is not the only statement in its block.
At most n mutants, chosen in a fixed order (file, line, operator) so a run can be repeated.
R3: Coverage: before mutating, run the gate's test command once in the warm clone, recording with `sys.monitoring` (or `sys.settrace` below 3.12) which test ids execute each added line. Each mutant then runs only the test ids that execute its line. A mutant whose line no test executes is reported `uncovered` without being run.
R4: Each mutant runs in its own process, with the mutated module loaded through an import hook or a per-mutant copy of only the changed package directory. The warm clone itself is never changed. Mutants run in parallel, `os.cpu_count()` at a time, and the test run stops at the first failure.
R5: Time limit per mutant: 2 × the measured time of its selected tests, plus 1 s. A mutant that times out counts as `killed`, with the reason `timeout`.
R6: Verdicts are cached in the job store, keyed by (sha256 of the file's text, line, operator). A later delivery of the same job reuses the verdict of a mutant whose key is unchanged and records `cached: true`.
R7: The report gets `checks.mutants`: n, made, killed, survived, uncovered, cached and wall time in seconds. Every survived or uncovered mutant becomes an open item of kind `mutant`, with the file, line, operator and the mutated line.
R8: On this repository with `mutants: 10`, the check adds less than 10 s of wall time to `job_judge` once the warm clone is built. A test measures it and prints the number.

## Edge cases
E1: no added `.py` lines → `checks.mutants` with made 0, not an error.
E2: a mutant that does not compile → not counted, and no item.
E3: a test that fails before mutation → the mutation check is skipped with the reason `baseline failing` (the gate check already fails the delivery).
E4: Python 3.11 → `sys.settrace`, with the same results.

```lightjob-examples
added "if a < b:" with a test only for a > b => survived mutant "<"→"<=" becomes item kind mutant
added "return x" with a test asserting the value => mutant "return None" killed
second delivery, same file text => every verdict cached true
```

```lightjob-scope
lightjob/**
tests/**
```

```lightjob-gate
warm: true
python -m compileall -q lightjob tests
python -m unittest discover -s tests -v
```
