# Skip import and __all__ deletions in Python mutation testing
Why: In real Python packages, the first lines of every file are `import` / `from ... import` statements and `__all__` metadata. Because `file_mutants` orders mutants by line number and `deletions` mutates imports, small mutant budgets (`mutants: 3` or `mutants: 9`) were spent entirely on top-of-file import deletions instead of testing logic inside functions.

## Requirements
R1: In `lightjob/mutants.py`, `deletions(node, lines)` skips `ast.Import`, `ast.ImportFrom`, and single-target assignments to `__all__` (`isinstance(stmt, ast.Assign)` with `len(stmt.targets) == 1`, `isinstance(stmt.targets[0], ast.Name)`, and `stmt.targets[0].id == "__all__"`). All other operators, ordering, and mutant caps remain unchanged.
R2: Update the two existing tests in `tests/test_mutants.py` whose fixture files start with `import` lines (`CoverageOverBudgetTests.test_coverage_past_the_budget_makes_every_mutant_not_run` and `MutantsOverBudgetTests.test_finished_verdicts_count_and_the_rest_are_not_run`) so their expected mutant lists and counts reflect that `import` statements are no longer mutated.
R3: Add unit tests in `tests/test_mutants_venv.py` verifying that `file_mutants` produces zero mutants for `import os`, `from pathlib import Path`, and `__all__ = ["f"]`, while still generating logic mutants (`< -> <=`, `return -> return None`, `delete statement`) for functions below them.

## Edge cases
E1: A file containing only `import` statements and `__all__ = [...]` (such as a package `__init__.py` re-export module) produces 0 mutants.
E2: A regular assignment such as `FLAG = True` or `LIMIT = 3` at module top level is still mutated as before.

```lightjob-context
lightjob/mutants.py#deletions
tests/test_mutants.py#CoverageOverBudgetTests
tests/test_mutants.py#MutantsOverBudgetTests
```

```lightjob-scope
lightjob/mutants.py
tests/test_mutants.py
tests/test_mutants_venv.py
```

```lightjob-gate
timeout: 900
warm: true
fast: python -m unittest tests.test_mutants_venv tests.test_mutants -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
