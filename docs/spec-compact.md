# Compact tool answers
Why: every byte a tool returns costs the worker or judge tokens.

## Requirements
R1: Every tool answer is JSON without indentation or spaces after separators.
R2: `job_judge` returns only: `passed`, per check `{passed}` plus `failed` details only for a failed check, the gate command exit codes and seconds, and `open_items` as `[id, kind, file, line, text]` with text cut at 120 characters. The full report stays on disk at its path, which the answer gives once.
R3: `job_brief` leaves out empty lists and empty objects, and gives `rounds` only for rounds that have a verdict.
R4: A test measures the answer bytes of `job_brief` and `job_judge` on this repository's job for spec-compact.md, before and after, and asserts each is at most half of before. It prints both numbers.

## Edge cases
E1: a failed gate command → its last 20 log lines are in the answer, nothing more.

```lightjob-scope
lightjob/**
tests/**
```

```lightjob-gate
warm: true
python -m compileall -q lightjob tests
python -m unittest discover -s tests -v
```
