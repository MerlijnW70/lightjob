# job_inspect: the full text of an open item, and the diff of a delivery, over MCP
Why: `job_judge` cuts each open item to 120 characters, so a judge accepts deviations it never read in full (jobs 51 and 53), and it never shows the delivered code; a judge without access to the state directory on disk (a sandboxed client) cannot read either. The judge answer stays short; the detail comes only when asked for.

## Requirements
R1: A new tool `job_inspect` with `job` and exactly one of `item` (an open item id such as `item-2`) or `diff` (true). It reads the job's latest report and delivery.
R2: With `item`: returns the item's id, kind, file, line and its whole text, plus for a deviation the whole deviation line from notes.md as delivered.
R3: With `diff`: returns the unified diff the delivery's patches make, as `git format-patch` wrote it, and the list of changed files with lines added and removed each. An optional `file` limits the diff to that path. A diff over 64 KiB is cut at a line boundary and the answer says `truncated` with the full size in bytes.
R4: Refused, naming what is wrong: a job without a report (for `item`) or without a delivery (for `diff`), an item id the report does not have, a `file` the delivery does not change, `item` and `diff` together or neither.
R5: The README's tool table lists `job_inspect` (as `tests/test_readme.py` requires); the tool count in `tests/test_server.py` and in `server.py`'s unknown-tool message (now `thirteen`) and the exact tool-name list of the tools/list test in `tests/test_lightjob.py` are updated; no other existing test changes.
R6: Tests: R1-R4, each refusal of R4, a deviation longer than 120 characters returned whole, a diff limited to one file, and a diff cut at 64 KiB.

```lightjob-context
lightjob/server.py#judge_answer
lightjob/server.py#call_tool
lightjob/jobs.py#judge
```

```lightjob-scope
lightjob/**
tests/test_inspect.py
tests/test_server.py
tests/test_lightjob.py
README.md
docs/spec.md
```

```lightjob-gate
warm: true
fast: python -m unittest tests.test_inspect -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
