# Point the worker at the code, run the gate for it quietly
Why: a worker spends most of its tokens finding and reading code and reading full logs.

## Requirements
R1: A spec may hold a fenced `lightjob-context` block. Each line is `path:start-end` (1-based, inclusive) or `path#name`, where `name` is a function, class, struct, impl or fn defined in that file; `#name` takes the definition from its line through the end of its body (Python: by indentation; brace languages: by matching braces).
R2: `job_brief` returns `context`: a list of `{ref, text}` with the text of each line at the job's commit, in block order. Total text is capped at 12000 characters; past the cap an item gets `cut: true` and its text ends at the cap.
R3: `job_post` refuses a context line whose file is missing at the commit, whose range is outside the file, or whose `#name` is not found, naming the line.
R4: New tool `job_gate(job, dir)` runs the job's gate with its env in the clone `dir`, and returns per command only the exit code and seconds, plus for a failing command its last 30 output lines. Nothing else.
R5: `job_brief` `deliver` ends with: "Final message: the delivery sha256, the gate result, the deviations. Nothing else." and `rules` gains: "Run the gate with job_gate; do not read full logs."
R6: Tests cover R1-R5, including `#name` for a Python function and a Rust fn, the cap, each refusal, and job_gate on a passing and a failing gate.

## Edge cases
E1: a spec without `lightjob-context` → `context` left out of the brief.
E2: `job_gate` on a dir that is not a git clone of the job's repo → an MCP error naming the dir.

```lightjob-context
lightjob/judge.py#run_gate_command
lightjob/judge.py#prepare_clone
lightjob/server.py:80-130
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
