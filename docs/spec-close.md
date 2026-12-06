# job_close: close a job that will not be done
Why: grit job 27 was replaced by job 28 after a spec error, and job 8 by job 9; both stay `open` in job_status for ever, because no tool can close a job.

## Requirements
R1: A new tool `job_close` with `job` and `reason` (text, required, not empty). It records `closed` (the reason and a UTC time) on the job and returns the job's summary.
R2: `job_close` is refused for a job that is paid, and for a job that is already closed, with a message naming the job and its state.
R3: A closed job's state in job_status, job_brief and every summary is `closed`; job_status with `job` shows the reason.
R4: job_deliver, job_judge, job_verdict, job_pay and job_gate are refused for a closed job, with a message naming the job and saying it is closed.
R5: Ledgers written before this change (jobs without the `closed` field) load and behave as before.
R6: Tests: R1-R5, including a refusal for each tool in R4 and loading an old ledger.
R7: The suite takes at most 1 s longer than at the base commit, both measured the same way on the same machine one after the other; notes.md gives both times.

```lightjob-context
lightjob/jobs.py#state
lightjob/jobs.py#pay
lightjob/jobs.py#status
```

```lightjob-scope
lightjob/**
tests/**
```

```lightjob-gate
warm: true
fast: python -m unittest tests.test_lightjob -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
