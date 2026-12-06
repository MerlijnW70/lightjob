# Judge in the background, so long gates and mutants outlive a client's tool timeout
Why: MCP clients stop waiting for a tool after about 120-180 s (Claude Code moved `job_judge` of job 56 to the background after 120 s; Gemini's client timed out at 180 s), while a Rust gate or `mutants: cargo` run takes minutes. A Gemini user had to cut `mutants-budget` to 45 s to keep `job_judge` working, though that budget let cargo-mutants find a real bug.

## Requirements
R1: `job_judge` starts the judging of the latest delivery in a separate process (`python -m lightjob` with the same state directory, in a mode that judges one delivery and exits) and waits for it at most `wait` seconds, a new optional argument from 0 to 110, default 90. When the report is written in time it answers exactly as today.
R2: When the wait ends first, `job_judge` answers `{"job", "delivery", "state": "judging", "seconds"}` (seconds since the judging started), and the judging goes on after the answer and after the server exits.
R3: A later `job_judge` for the same delivery does not start a second judging: while it runs it waits again as in R1-R2; once the report exists it returns the report's answer at once, instead of today's "already judged" refusal. A delivery that already has a report is never judged again.
R4: The judging process writes only the report (atomically, as today) and a status file of its own; the ledger (`job.json`) is written by the server alone. The status file holds the process id, the start time and, when the process ends without a report, its exit code and the last 20 lines of its output.
R5: When the judging process has ended without a report, `job_judge` answers with the failure from the status file, and the next `job_judge` starts a new judging.
R6: `job_status` with `job` shows a running judging with its delivery and seconds.
R7: `job_verdict`, `job_pay` and `job_merge` refuse while a judging of the job runs, naming it.
R8: The README's `job_judge` row says it may answer `judging`, and its tool schema gives `wait`.
R9: Tests: a judging that finishes within `wait`; one that outlives `wait` (a gate command that sleeps) giving `judging` and later the report, with a server restarted in between; a second call during a judging not starting another; a judging process that dies giving its failure, then a new judging; R7's refusals; `wait` 0 and out-of-range values.

```lightjob-context
lightjob/jobs.py#judge
lightjob/server.py#call_tool
lightjob/server.py#main
```

```lightjob-scope
lightjob/**
tests/test_judge_background.py
tests/test_server.py
tests/test_lightjob.py
README.md
```

```lightjob-gate
timeout: 900
warm: true
fast: python -m unittest tests.test_judge_background -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
