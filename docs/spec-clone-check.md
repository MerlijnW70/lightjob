# The worker's clone in job_resume: where it is, and whether work in it would be lost
Why: a worker's clone holds the work between `job_gate` and `job_deliver`, and it often lives in a session scratchpad under a temporary folder (job 64's was `...\Temp\claude\s\194203734989\scratchpad\w64`). After a `/clear` nobody knows where it is, and work committed or changed there but not delivered is lost silently.

## Requirements
R1: `jobs/<id>/clone.json`, written with `store.write_atomic`, holds `{"path": <resolved clone path>, "head": <HEAD sha or null>, "recorded": <now()>}`; the newest write wins. `Lightjob.gate` writes it after the gate commands ran, fast or full; for a fast gate it reads HEAD with a `rev-parse HEAD` in the clone, recording `head` null when that fails. `Lightjob.deliver_clone` writes it only after the delivery succeeded, with the delivered HEAD. A gate or delivery refused before it runs (bad directory, closed job, failed checks) writes nothing. The answers of `gate` and `deliver` are unchanged.
R2: A new function `judge.git_probe(args, cwd)` runs `git --no-optional-locks <args>` with `cwd`, stdin from the null device, output captured, a 10 s timeout and environment variable `GIT_OPTIONAL_LOCKS=0`, and answers the stripped stdout, or None when git times out, cannot start (`OSError`) or exits nonzero. It never retries and never raises for these cases.
R3: `job_resume` with `job` always has the key `clone` (the expected key set `KEYS` in `tests/test_resume.py` gains it). It is null when no `clone.json` exists or it is not valid JSON; else `{"path", "exists", "dirty", "undelivered", "temporary", "warnings"}`:
- `exists`: the path is a directory holding `.git`;
- `dirty`: whether `git_probe(["status", "--porcelain", "--untracked-files=no"])` printed anything; null when the clone does not exist or the probe gives None;
- `undelivered`: the integer `git_probe(["rev-list", "--count", "<base>..HEAD"])` gives, where `<base>` is the `head` of the latest delivery when that delivery has a `head`, else the job's pinned `commit`; null when the clone does not exist or the probe gives None;
- `temporary`: true when `os.path.commonpath` of the normcased resolved clone path and the normcased resolved `self.temp_root` equals the latter; `Lightjob.temp_root` is an instance attribute defaulting to `tempfile.gettempdir()`;
- `warnings`: in this order, `"clone missing: <path>"` when not `exists`; `"uncommitted changes in <path>"` when `dirty`; `"<n> commits not delivered in <path>"` when `undelivered` > 0 and the job is `open` or `failed`; `"clone in a temporary folder: <path>"` when `temporary` and the job is neither paid nor closed.
R4: The probes of R3 are the only processes `resume` starts, and only with `job`. `resume` without `job`, `next_action` and `brief` start none. `test_resume_changes_no_file_and_starts_no_process` stays unchanged and passes. Without `job`, a listed job whose `clone.json` names a path that does not exist gains `"clone_missing": true`; others have no such key.
R5: In the answer of `resume` with `job` only, when `next.tool` is `job_brief` or `job_deliver` and `clone.undelivered` > 0, `next.why` gains the suffix `; the clone <path> holds <n> undelivered commits: run job_gate with full=true there, then job_deliver`. Assertions in `tests/test_resume.py` that compare `next.why` exactly for jobs that now have a clone record may be updated to the suffixed text; no other assertion there changes.
R6: `RULES` in `lightjob/jobs.py` gains, right after `"Never change the job's repository itself; work in a clone."`, the rule `"Keep your clone outside temporary folders, for example under your home folder; job_resume warns about a clone in a temporary folder."`; every existing rule stays word for word, and the rule count asserted in `tests/test_lightjob.py` goes from 10 to 11.
R7: Tests in `tests/test_clone_check.py`: R1 for a fast gate, a full gate, a delivery from a clone, a refused gate and a refused delivery writing nothing; R2 for success, a nonzero exit, and a missing directory; R3 for no record, an invalid record, a missing clone, a clean clone with 0 and with 2 undelivered commits (before any delivery and after one), a dirty clone, `temporary` true and false by setting `temp_root` per test to the test's base directory or to a sibling folder, and git failing (a `.git` file with invalid content); the warning order; R4's `clone_missing`; R5's suffix; and that `resume` leaves the clone's `git status --porcelain` output, HEAD and the mtime of `.git/index` unchanged.

## Edge cases
E1: A clone path recorded on another drive that no longer exists gives `exists: false`, `dirty: null`, `undelivered: null` and the missing warning, never an exception.
E2: A paid or closed job with a recorded clone still shows `clone`, without the temporary warning.

```lightjob-context
lightjob/jobs.py#gate
lightjob/jobs.py#deliver_clone
lightjob/jobs.py#resume
lightjob/jobs.py#next_action
lightjob/judge.py#git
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
