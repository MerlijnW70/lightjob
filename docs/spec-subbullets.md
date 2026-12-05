# Deviations: an indented sub-bullet belongs to the line above it
Why: grit job 23 listed its E2 limits as indented sub-bullets under the E2 deviation; job_judge made each one an open item without an id, and job_verdict refused the pass.

## Requirements
R1: In `notes.md` under `Deviations`, a line that starts with more spaces than the deviation line above it (an indented `-` or `*` item, or indented text) is part of that deviation: its text is appended to the deviation's text, and it makes no item of its own.
R2: The deviation's `refs` come from the whole text, so an id named only in a sub-bullet counts.
R3: A sub-bullet under no deviation (the first line under `Deviations` is indented) is a deviation of its own, as today.
R4: Tests: the job 23 shape (one `- E2: limits:` line with seven indented `- ...` lines) gives one item with refs `["E2"]`; an id only in a sub-bullet is found; R3.
R5: The idle suite takes no longer than at the base commit (11.6-11.8 s measured at 900e189); if it would grow, buy the time back elsewhere in the suite.

```lightjob-context
lightjob/judge.py#deviation_lines
lightjob/judge.py#deviation_refs
```

```lightjob-scope
lightjob/**
tests/**
```

```lightjob-gate
warm: true
fast: python -m unittest tests.test_lightjob -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
