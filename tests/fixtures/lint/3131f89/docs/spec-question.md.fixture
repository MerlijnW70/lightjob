# job_question: a worker asks before building, the poster answers or amends the spec
Why: in blendo job 45 the worker found two requirements that could not both hold, but could only say so in the delivery's deviations, after an hour of work. A worker who finds a contradiction or a gap at the start should be able to ask, and the poster should fix the spec, not accept a deviation afterwards.

## Requirements
R1: A new tool `job_question` with `job` and `text` (not empty) records a question with an id (`q1`, `q2`, ... per job), the text and a UTC time, and returns it. It is refused for a job that is closed or paid.
R2: A new tool `job_answer` with `job`, `question` and `text` (not empty), and optionally `spec` and `commit` together: records the answer. With `spec` and `commit` it adds a new spec version to the job: the file at that commit, accepted by the same checks `job_post` makes on a spec (moved into one function both use); the job keeps its id, bounty, questions and deliveries.
R3: Each spec version records `rel`, `path`, `commit`, `sha256`, `commit_sha256` and the UTC time it was pinned. A job written before this change has one version, made from its `spec` and `commit`. Each delivery records the number of the spec version that was current when it was made.
R4: `job_judge` judges a delivery against its own spec version: that version's commit is the base of the clone, the patches and the scope diff, and that version's text gives scope, gate and evidence of deviations. A version that is not the current one is checked only against its commit, not against the file on disk. The report names the version's number and sha256.
R5: `job_verdict` refuses a pass while any question of the job is open, naming the open ids; answering them lifts the refusal.
R6: job_brief and job_status with `job` show every question with its answer or `open`, and every spec version with its commit and time; job_brief gives the current version's requirements, scope and gate, and says which commit to build on.
R7: A new spec version clears the job's mutant cache, so results of the old gate are not reused.
R8: `tests/test_server.py`'s count of job tools is updated to the new count; no other existing test changes.
R9: Ledgers written before this change load and behave as before.
R10: Tests: R1-R9 and E1-E3, including an amendment that changes the gate and the commit, a delivery made before and one after it each judged against its own version, and an open question blocking a pass until answered.
R11: The suite takes at most 2 s longer than at the base commit, both measured the same way on the same machine one after the other; notes.md gives both times.

## Edge cases
E1: `job_answer` for a question id the job does not have, or one already answered → refused, naming the id; `spec` without `commit`, or `commit` without `spec` → refused.
E2: A new version whose spec fails `job_post`'s checks → refused, and the job keeps its versions as they were.
E3: Every open item of every kind keeps the `file` and `text` keys `server.py` reads.

```lightjob-context
lightjob/jobs.py#post
lightjob/jobs.py#judge
lightjob/jobs.py#verdict
lightjob/jobs.py#brief
lightjob/judge.py#judge_delivery
```

```lightjob-scope
lightjob/**
tests/**
docs/spec.md
```

```lightjob-gate
warm: true
fast: python -m unittest tests.test_lightjob -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
