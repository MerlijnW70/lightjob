# job_brief and structured specs
Why: the worker must get the exact work and rules from one tool call, and the spec holds only what is particular to the job.

## Requirements
R1: New tool `job_brief(job)` returns a JSON object with these keys: `job`, `title`, `repo`, `commit`, `base` (equal to `commit`), `spec_sha256`, `requirements`, `edge_cases`, `examples`, `scope`, `gate`, `env`, `rules`, `deliver`, `rounds`.
R2: `requirements` is a list of `{id, text}` taken from the spec's `## Requirements` section. Each item starts at a line that matches `R<number>: <text>`. Text continues on the following lines until the next item line or the next heading. `edge_cases` is built the same way from `## Edge cases` with `E<number>:`.
R3: `examples` is a list of `{call, expect}` from a fenced `lightjob-examples` block. Each example is one line `<call> => <expect>`, split at the first ` => `.
R4: `rules` is the fixed list of standard rules, held in code and the same for every job:
- English only.
- No comments and no docstrings, unless the gate says `comments: allowed`.
- No skipped tests, no special cases for tests, no TODOs.
- Every number written comes from a command that was run.
- Each deviation names the requirement or edge case it touches (`R<n>` or `E<n>`), or `none`.
- Commit only source files.
- Never change the job's repository itself; work in a clone.
R5: `deliver` gives the exact delivery instructions, built from the job:
- a directory holding `patches/` from `git format-patch <commit>..HEAD`, `notes.md` and `gate.log`;
- the tool call `job_deliver(job, dir)`.
R6: `rounds` lists every earlier delivery of the job with its verdict, its reason, and its accepted and rejected answers, oldest first.
R7: `job_post` refuses a spec that has no `## Requirements` section, or that has two items with the same id.
R8: In `job_judge`, a line under `Deviations` in `notes.md` becomes an open item unless it is `none` (as today). The item's `refs` field lists the ids it names. A deviation line that names no id, and is not `none`, gets `refs: []` and the flag `unreferenced: true`.
R9: `job_verdict` refuses a pass while any open item has `unreferenced: true`.

## Edge cases
E1: a spec without `## Edge cases` or without `lightjob-examples` → empty lists, not an error.
E2: an `R` line inside a fenced block → not a requirement.
E3: `job_brief` on an unknown job → an MCP error naming the job.
E4: a deviation line `R2, E1: changed the format` → refs `["R2", "E1"]`.

```lightjob-examples
job_brief("1") => keys equal the R1 list
deviation "R3: split at first arrow only" => refs ["R3"], unreferenced false
deviation "used another base" => refs [], unreferenced true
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
