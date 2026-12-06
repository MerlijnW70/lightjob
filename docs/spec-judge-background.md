# Judge in the background, so long gates and mutants outlive a client's tool timeout
Why: MCP clients stop waiting for a tool after about 120-180 s (Claude Code moved `job_judge` of job 56 to the background after 120 s; Gemini's client timed out at 180 s), while a Rust gate or `mutants: cargo` run takes minutes. A Gemini user had to cut `mutants-budget` to 45 s to keep `job_judge` working, though cargo-mutants had just found a real bug with a longer budget.

## Requirements
R1: `Lightjob.judge(job)` keeps its synchronous behaviour, signature and refusals, so every existing caller and test is unchanged. The tool `job_judge` instead uses new methods `judge_start(job)` and `judge_wait(job, seconds)`, and `python -m lightjob --dir <state> --judge-one <job> <n>` judges delivery n of the job by calling `Lightjob.judge` and exits (0 when the report is written, 1 otherwise), speaking no MCP on stdout.
R2: `judge_start` refuses as `judge` does today when the spec or the delivery sha256 no longer matches, then creates `jobs/<id>/judging/<n>.json` with `os.open(..., O_CREAT | O_EXCL)` holding the start time and the child's process id, and starts the child with `sys.executable`, stdin from the null device, stdout and stderr to `jobs/<id>/judging/<n>.log`, and on Windows `creationflags` `CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS | CREATE_NO_WINDOW | CREATE_BREAKAWAY_FROM_JOB` (falling back to the flags without `CREATE_BREAKAWAY_FROM_JOB` when that start is refused), elsewhere `start_new_session=True`, so it outlives the server and opens no window.
R3: The child rewrites the status file with `write_atomic` every 5 s with a `heartbeat` time, and at its end with its exit code; it writes nothing else but the report (through `Lightjob.judge`) and its log. The server alone writes `job.json`. Readers of the status file retry on a JSON error for up to 1 s.
R4: A judging runs while its status file exists, the report does not, no exit code is recorded and the heartbeat (or, before the first heartbeat, the start time) is less than 60 s old. Otherwise a judging without a report has failed: its failure is the exit code, or `unknown` when none was recorded, with the last 20 lines of its log.
R5: `job_judge` takes an optional integer `wait` from 0 to 110 (default 90; a bool or other value is refused). It returns the report's answer, as today, when the latest delivery has a report. While a judging of it runs, it waits up to `wait` seconds for the report. With neither, it starts a judging (R2) and waits the same way. If the report has not come when the wait ends, it answers `{"job", "delivery", "state": "judging", "seconds"}` (seconds since the start).
R6: A judging that failed (R4) is answered once with `{"job", "delivery", "state": "failed", "failure", "log"}` and its status file is removed, so the next `job_judge` starts a new one. A second caller that finds the status file of a running judging never starts another, also when two servers race (the `O_EXCL` create decides).
R7: `job_deliver`, `job_gate`, `job_close`, `job_verdict`, `job_pay` and `job_merge` refuse while a judging of the job runs, naming the delivery and its seconds; `job_status` with `job` shows it as `judging: {"delivery", "seconds"}`.
R8: `judge_answer` and `evidence_images` in server.py pass an answer with `state` through unchanged; for answers without `state` they behave as today, so their existing tests in `tests/test_server.py`, `tests/test_evidence.py`, `tests/test_question.py` and `tests/test_repeat.py` may gain cases but keep every current assertion. The README's `job_judge` row mentions `wait` and the `judging` answer; the tool schema lists `wait` with minimum 0 and maximum 110.
R9: Tests in `tests/test_judge_background.py`: a judging that finishes within `wait`; a gate command that sleeps longer than `wait` giving `judging`, then the report through a new `Lightjob` on the same state directory; `wait` 0 returning `judging` at once; a second call during a judging not starting another (one log, one child); a child killed by its process id giving `failed` with its log tail, then a new judging; a stale heartbeat counting as failed; each R7 refusal; `wait` of -1, 111, true and 1.5 refused; the status file read mid-write retried.

```lightjob-context
lightjob/jobs.py#judge
lightjob/server.py#call_tool
lightjob/server.py#main
lightjob/store.py#write_atomic
```

```lightjob-scope
lightjob/**
tests/test_judge_background.py
tests/test_server.py
tests/test_lightjob.py
tests/test_readme.py
tests/test_evidence.py
tests/test_question.py
tests/test_repeat.py
README.md
```

```lightjob-gate
timeout: 900
warm: true
fast: python -m unittest tests.test_judge_background -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
