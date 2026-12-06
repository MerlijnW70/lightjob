# job_question: a worker asks before building, the poster answers or amends the spec
Why: in blendo job 45 the worker found two requirements that could not both hold, but could only say so in the delivery's deviations, after an hour of work. A worker who finds a contradiction or a gap at the start should be able to ask, and the poster should fix the spec, not accept a deviation afterwards.

## Requirements
R1: A new tool `job_question` with `job` and `text` (not empty) records a question with an id (`q1`, `q2`, ... per job), the text and a UTC time, and returns it. It is refused for a job that is closed or paid.
R2: A new tool `job_answer` with `job`, `question` and `text` (not empty), and optionally `spec` and `commit`: records the answer. With `spec` and `commit` it re-pins the job's spec to that file at that commit, exactly as `job_post` pins it (same checks and refusals), and records the old and new spec sha256 on the job; the job keeps its id, bounty and deliveries.
R3: job_brief and job_status with `job` show every question with its answer or `open`, and every spec the job has had with the time it was pinned. job_brief gives the current spec's requirements, scope and gate.
R4: `job_judge` judges a delivery against the spec that was pinned when the delivery was made; its report names that spec's sha256. Every question still open when `job_judge` runs becomes an open item of kind `question`.
R5: Ledgers written before this change load and behave as before.
R6: Tests: R1-R5, including an amendment that changes the gate, a delivery made before and one made after it judged each against its own spec, and an open question blocking a pass until answered.
R7: The suite takes at most 2 s longer than at the base commit, both measured the same way on the same machine one after the other; notes.md gives both times.

## Edge cases
E1: `job_answer` for a question id the job does not have, or one already answered → refused, naming the id.
E2: A re-pin whose spec fails `job_post`'s checks → refused, the job keeps its current spec.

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
