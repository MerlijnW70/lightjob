# The worker's clone in job_resume: where it is, and whether work in it would be lost
Why: a worker's clone holds the work between `job_gate` and `job_deliver`, and it often lives in a session scratchpad under a temporary folder (job 64's was `...\Temp\claude\s\194203734989\scratchpad\w64`). After a `/clear` nobody knows where it is, and work committed or changed there but not delivered is lost silently.

## Requirements
R1: Every `Lightjob.gate` call, fast or full, and every `Lightjob.deliver_clone` that delivers, writes `jobs/<id>/clone.json` with `store.write_atomic`, holding `{"path": <resolved clone path>, "head": <HEAD sha>, "recorded": <now()>}`; the newest call wins. A gate call that is refused before it runs (bad directory, closed job) writes nothing. The answers of `gate` and `deliver` are unchanged.
R2: `job_resume` with `job` gains the key `clone`: null when no `clone.json` exists or it is not valid JSON; else `{"path", "exists", "dirty", "undelivered", "temporary", "warnings"}`:
- `exists`: the path is a directory holding `.git`;
- `dirty`: `git status --porcelain --untracked-files=no` in the clone prints anything (null when the clone does not exist or git fails);
- `undelivered`: the number of commits `git rev-list --count <base>..HEAD` gives, where `<base>` is the `head` of the latest delivery when it has one, else the job's pinned `commit` (null when the clone does not exist or git fails);
- `temporary`: the resolved path lies inside `tempfile.gettempdir()` (compared after `os.path.normcase`);
- `warnings`: in this order, `"clone missing: <path>"` when not `exists`; `"uncommitted changes in <path>"` when `dirty`; `"<n> commits not delivered in <path>"` when `undelivered` > 0 and the job is `open` or `failed`; `"clone in a temporary folder: <path>"` when `temporary` and the job is neither paid nor closed.
R3: The git commands of R2 run with `cwd` the clone, a 10 s timeout each, stdin from the null device, and never change the clone; a timeout or nonzero exit counts as git failing. They are the only processes `resume` starts, and only with `job`. Job 65's R1 ("starts no process") is narrowed accordingly: `test_resume_changes_no_file_and_starts_no_process` in `tests/test_resume.py` stays unchanged and keeps passing, because its job has no clone record.
R4: `job_resume` without `job` gains `"clone_missing": true` on a listed job whose `clone.json` names a path that does not exist, and no `clone_missing` key otherwise; it starts no process.
R5: When `next.tool` is `job_brief` or `job_deliver` and `undelivered` > 0, `next.why` ends with `; the clone <path> holds <n> undelivered commits: run job_gate with full=true there, then job_deliver`.
R6: `RULES` in `lightjob/jobs.py` gains, after `"Never change the job's repository itself; work in a clone."`, the rule `"Keep your clone outside temporary folders, for example under your home folder; job_resume warns about a clone in a temporary folder."`; every existing rule stays word for word.
R7: Tests in `tests/test_clone_check.py`: R1 for a fast gate, a full gate, a delivery from a clone, and a refused gate writing nothing; R2 for no record, an invalid record, a missing clone, a clean clone with 0 and with 2 undelivered commits (before any delivery and after one), a dirty clone, a clone inside and one outside the temp folder (build the outside one under the test's own base directory and make it count as outside by giving the `Lightjob` instance a `temp_root` attribute that `resume` uses instead of `tempfile.gettempdir()`, set per test), and git failing (an invalid `.git` file); the warning order; R4 with and without a missing clone; R5's suffix; and that `resume` leaves the clone's `git status --porcelain` and HEAD unchanged.

## Edge cases
E1: A clone path recorded on another machine or drive that no longer exists gives `exists: false`, `dirty: null`, `undelivered: null` and the missing warning, never an exception.
E2: A paid or closed job with a recorded clone still shows `clone`, without the temporary warning.

```lightjob-context
lightjob/jobs.py#gate
lightjob/jobs.py#deliver_clone
lightjob/jobs.py#resume
lightjob/jobs.py#next_action
lightjob/jobs.py#brief
lightjob/store.py#write_atomic
```

```lightjob-scope
lightjob/**
tests/test_clone_check.py
tests/test_resume.py
tests/test_server.py
tests/test_lightjob.py
README.md
```

```lightjob-gate
timeout: 900
warm: true
fast: python -m unittest tests.test_clone_check tests.test_resume -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
