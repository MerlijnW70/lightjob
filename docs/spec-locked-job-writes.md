# Write job state under the store lock

Why: only `post`, `pay` and `_gate_folder` take the store lock, so two sessions on one state directory overwrite each other: of 60 questions asked by 4 clients 15 were stored. A lock file counts as abandoned after 60 s, so holding it for a whole merge is no answer either.

## Requirements

R1: In `lightjob/jobs.py`, `question`, `answer`, `close`, `reopen`, `verdict`, `pay`, the delivery functions and `merge` hold `store.lock()` from the `load_job` a change is based on, through the checks on that job, to its `save_job`. The lock is not re-entrant and is never taken twice by one call.
R2: While the lock is held no gate or merge command runs, no file tree is copied or removed, and no spec is checked or linted. `answer` checks and lints a new spec version before it takes the lock.
R3: `merge` applies and tests the patches without the lock. Afterwards it takes the lock, loads the job again, appends its record to the `merges` of that job with `attempt` one more than their number, sets `merge_due` false when it merged, and saves.
R4: `_deliver_dir` builds the copy, the tar and the sha256 file in a new folder of `deliveries` whose name starts with `.new-`, and under the lock renames that folder with `replace_with_retry` to the number of the delivery and saves the job. The recorded `tar` and `files` name the final folder. When anything raises, the `.new-` folder is removed and the job is unchanged.
R5: When the folder of the next delivery number exists although the job does not record it, `_deliver_dir` renames it to `<n>.unrecorded-` followed by 8 hex characters and delivers, instead of refusing.
R6: When the ledger already holds a payment with the same `job` and `delivery_sha256`, `pay` stores that payment in the job and returns it, and the ledger gains no entry.
R7: In `lightjob/store.py`, `lock` writes a random token into the lock file and on exit removes the file only while it still holds that token. A waiter removes a lock older than `stale` only while it holds a second file `.<name>.lock.break`, created with `O_CREAT | O_EXCL`, and only when the lock is still older than `stale` at that time; a `.break` file older than `stale` is itself removed. `LOCK_TIMEOUT_SECONDS` becomes 75, more than `LOCK_STALE_SECONDS`.
R8: `Store.load_job` and `Store.load_ledger` retry when the file cannot be opened for lack of permission, for as long as an atomic write retries its replace, because Windows refuses to open a file while it is being replaced.
R9: In `run_judging`, an `OSError` while writing one heartbeat does not end the heartbeat thread; the next beat writes again.
R10: In `tests/test_fast_prune.py`, `tests/test_compact_resume_prune.py` and `tests/test_no_window.py`, no test changes what other threads see of a shared module or class such as `os`, `shutil`, `subprocess`, `sys`, `time` or `pathlib.Path`, because the full suite runs other tests in parallel threads of the same process. A test replaces the name in the `lightjob` module it tests with a stand-in object, and the stand-in, or a replaced method, gives its own values only to the thread of that test and the real ones to every other thread. Their assertions stay.
R11: Add `tests/test_locked_job_writes.py` with a test for each of R1 to R9 and E1 to E5. No assertion of an existing test is removed or loosened.

## Edge cases

E1: 4 `Lightjob` instances on one state directory that ask 15 questions each from 4 threads end with 60 stored questions with ids `q1` to `q60`, and no call raises.
E2: A question asked while the merge commands of a job run is still stored after the merge, and the merge record is stored too.
E3: A `_deliver_dir` whose tar writing raises `OSError` leaves no `.new-` folder, and the next delivery gets number 1.
E4: A `pay` that fails between writing the ledger and saving the job, called again, leaves 1 payment in the ledger.
E5: A lock whose file was replaced by another holder's token is still there after the first holder leaves.

```lightjob-context
lightjob/store.py#Store
lightjob/store.py#replace_with_retry
lightjob/jobs.py#question
lightjob/jobs.py#answer
lightjob/jobs.py#close
lightjob/jobs.py#reopen
lightjob/jobs.py#deliver_clone
lightjob/jobs.py#_deliver_dir
lightjob/jobs.py#verdict
lightjob/jobs.py#pay
lightjob/jobs.py#merge
lightjob/jobs.py#run_judging
lightjob/jobs.py#_gate_folder
```

```lightjob-scope
lightjob/store.py
lightjob/jobs.py
tests/test_locked_job_writes.py
tests/test_fast_prune.py
tests/test_compact_resume_prune.py
tests/test_no_window.py
```

```lightjob-gate
timeout: 600
warm: true
mutants: 8
mutants-budget: 180
max-diff: 600
fast: python -m unittest tests.test_locked_job_writes tests.test_store tests.test_audit_core tests.test_question tests.test_deliver_clone tests.test_merge tests.test_judge_background -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
