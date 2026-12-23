# Count a mutant as killed by timeout only when it times out alone

Why: a mutant whose tests run out of time counts as killed, also when the machine was only busy. In a check with 8 mutants that no test notices and a test that waits for its turn, 5 were reported as killed; in the work on job 100, 52 of 81 kills were timeouts and 2 of them hid real gaps in the tests.

## Requirements

R1: In `lightjob/mutants.py`, `mutation_check` runs a mutant whose first run ended as killed with reason `timeout` a second time, after all first runs have ended and with no other mutant running, with the same tests and the same limits. The verdict of the second run counts, so a mutant is killed with reason `timeout` only when its tests ran out of time twice.
R2: Second runs count against `mutants-budget`. A mutant whose second run cannot start or is stopped because the budget is used up gets the verdict `not_run` with reason `timeout`. It is not counted as killed, and it is no open item.
R3: The entry of a mutant with a second run, or with a second run that the budget prevented, holds `"rerun": true`. Other entries do not have the key.
R4: A verdict with reason `timeout` is not written to the cache of verdicts, and one that an earlier version wrote there is not used: that mutant runs again.
R5: The text of the option `mutants-budget` in `README.md` says that a mutant whose tests run out of time runs once more alone, within the budget, and counts under `not_run` when the budget does not allow that.
R6: Add `tests/test_timeout_reruns.py` with a test for each of R1 to R4 and E1 to E5. `mutants: cargo` and existing assertions do not change.

## Edge cases

E1: 8 mutants that no test notices, with a test that waits for something only one process can hold at a time, all get the verdict `survived` and give 8 open items, although first runs time out.
E2: A mutant that makes a loop endless is killed with reason `timeout` and has `"rerun": true`.
E3: A mutant whose first run times out and whose second run fails an assertion is killed with reason `failed`.
E4: A mutant whose first run times out when no budget is left is `not_run` with reason `timeout`, and `killed` stays 0.
E5: A cache that holds `{"verdict": "killed", "reason": "timeout"}` for a mutant that survives gives `survived` and `cached` 0, and the next check takes `survived` from the cache.

```lightjob-context
lightjob/mutants.py#mutation_check
lightjob/mutants.py#run_harness
lightjob/mutants.py#time_limit
lightjob/mutants.py#test_limits
lightjob/mutants.py#load_cache
```

```lightjob-scope
lightjob/mutants.py
README.md
tests/test_timeout_reruns.py
```

```lightjob-gate
timeout: 600
warm: true
mutants: 8
mutants-budget: 180
max-diff: 300
fast: python -m unittest tests.test_timeout_reruns tests.test_mutant_verdicts tests.test_mutants tests.test_mutants_pytest tests.test_audit_mutants tests.test_readme -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
