# Two-speed gate: fast lines for the worker, the full gate for the judge
Why: the worker iterates on a few tests; the judge runs everything once.

## Requirements
R1: A `lightjob-gate` line `fast: <command>` adds a command to the fast gate. Fast lines are not part of the full gate.
R2: `job_gate(job, dir)` runs the fast gate when the spec has fast lines, else the full gate. `job_gate(job, dir, full=true)` always runs the full gate. The answer says which ran: `"gate": "fast"` or `"full"`.
R3: `job_judge` always runs the full gate, never the fast lines.
R4: `job_brief` `gate` lists `fast` commands separately, and `rules` gains: "Iterate with job_gate; run it with full=true once before delivering."
R5: `job_post` refuses a `fast:` line with an empty command, naming the line.
R6: Tests cover R1-R5.

## Edge cases
E1: a spec without fast lines → `job_gate` runs the full gate and reports `"full"`.

```lightjob-context
lightjob/server.py:80-140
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
