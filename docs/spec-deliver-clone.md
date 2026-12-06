# Deliver straight from a clone
Why: every round a worker runs `git format-patch`, makes a delivery directory, copies the gate's log into `gate.log` and writes `notes.md` by hand; all of this session's workers did it on every job, and a user of another project named it the main friction left. lightjob knows the base commit and runs the gate itself, so it can pack the delivery.

## Requirements
R1: `job_deliver` takes either `dir` (as today, unchanged) or `clone` with `notes`, never both and never neither; the refusal names the arguments.
R2: With `clone`: the directory must be a git clone holding the job's current spec version commit. lightjob writes `patches/` with `git format-patch <that commit>..HEAD`, `notes.md` from `notes`, and `gate.log` (R3) into a fresh directory, and delivers it exactly as a `dir` delivery: same tar, sha256, record and judging.
R3: `job_gate` with `full=true` keeps the logs of each run in the job store, with the clone's path, its `HEAD`, each command's exit code and the time. `gate.log` of R2 is the logs of the latest such run on that clone at its current `HEAD`, in command order, each headed by the command and its exit code.
R4: With `clone`, `job_deliver` is refused, naming the cause and changing nothing: `HEAD` equals the base commit (nothing committed); a tracked file has uncommitted changes (named, at most 10); no `job_gate` with `full=true` ran on that clone at its current `HEAD`; `notes` is empty or has no `## Deviations` heading.
R5: job_brief gives delivering from the clone as the first way, with the call to make, and keeps the `dir` way. Exact assertions on the brief's deliver text or keys in `tests/test_lightjob.py` and `tests/test_evidence.py` may change for this and nothing else; no other existing test changes.
R6: Tests: R1-R5, including a delivery from a clone that `job_judge` passes, the same work delivered both ways giving the same patches and notes, each refusal of R4, and a gate run at an older `HEAD` not being used.

```lightjob-context
lightjob/jobs.py#deliver
lightjob/jobs.py#gate
lightjob/jobs.py#brief
```

```lightjob-scope
lightjob/**
tests/test_deliver_clone.py
tests/test_lightjob.py
tests/test_evidence.py
README.md
docs/spec.md
```

```lightjob-gate
warm: true
fast: python -m unittest tests.test_deliver_clone -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
