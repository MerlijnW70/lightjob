# Refuse state changes that lose or hide work

Why: a verdict can land on a round nobody judged, a delivery after a merge is paid but never merged, commits of a merge disappear from the patches, a gate run on uncommitted changes backs a delivery, one damaged job file stops every listing, and `--prune --clones` never says what it kept.

## Requirements

R1: `verdict` in `lightjob/jobs.py` takes an optional `delivery` number, which `job_verdict` offers as an integer. A value that is not an integer, or a number other than the latest delivery, is refused with both named. Without a number, a verdict is refused when the latest delivery has no report while an earlier delivery has a report and no verdict; the message says to give `delivery`.
R2: `_deliverable` refuses a job with a recorded merge that merged, and names the merged HEAD, so a delivery is refused before anything is copied and again under the lock.
R3: `deliver_clone` refuses a clone with a merge commit between the base commit and HEAD, names that commit, and says to rebase onto the base commit.
R4: When `job_answer` moved the job to another base commit while `deliver_clone` made its patches, `_save_delivery` refuses the delivery, names both commits, and the job is unchanged.
R5: `gate` with `full` true adds `"dirty": true` to `run.json` and to its answer when a tracked file of the clone has uncommitted changes before the first command runs. `gate_run` skips such a run, so it never backs a delivery.
R6: `status` and `resume` without a job id and `prune` skip a job whose `job.json` cannot be read or is not a JSON object, and list it under `broken` as `{"job", "error"}`. The key `broken` is absent when there is none, and the server keeps it when it shortens a list. While a job is broken, `prune` with `clones` removes no clone, because the clone can be the repository of that job: it lists each clone that it would otherwise remove under `kept`, with a reason that says a job file could not be read. With a job id these calls raise as they do now, and `python -m lightjob --resume` keeps printing nothing while a job is broken.
R7: `drafts` skips a file whose content is not an object with the text values `repo`, `rel` and `linted` and an integer `warnings`.
R8: `_number` refuses a value that is not finite.
R9: `close` accepts a paid job whose merge is due: it stores the reason and sets `merge_due` false, the state stays `paid`, and `resume` no longer lists the job. `prune` with `clones` leaves the clone of a paid job that was closed alone, as it does while a merge is due, because the work was never merged. With `paused` true it refuses such a job.
R10: `_preflight` takes its diff from the same function as `judge_delivery`, so `job_gate` warns about every line that the judge will scan.
R11: `prune_text` in `lightjob/server.py` adds a line `kept <job> <path>: <why>` for each entry of `kept` and a line `broken <job>: <error>` for each entry of `broken`, also when nothing was removed. The exit code does not depend on them.
R12: `new_lines` in `lightjob/judge.py` also reads a `+++` path that git writes in double quotes, and undoes its backslash escapes, so the lines of a file with such a name are scanned.
R13: The tool descriptions, the tool table in `README.md` and `RULES` say what the tools now do, and the rule about mutants says that the judge tries at most the `mutants` number of the gate.
R14: Add `tests/test_state_rules.py` with a test for each of R1 to R12 and E1 to E7. Existing assertions stay, with these exceptions: a repeated text that R13 rewords, the listing without a job id in `test_an_unreadable_job_raises_as_status_does` of `tests/test_resume.py`, and the setup of `test_r1_r2_a_change_starts_from_the_job_that_the_lock_protects` of `tests/test_locked_job_writes.py`, which delivers after a merge: its merge command may fail, so the attempt is stored without a merge.

## Edge cases

E1: A job with a judged delivery 1 without a verdict and an unjudged delivery 2 refuses a verdict without a number and one with `delivery` 1, and stores a fail with `delivery` 2.
E2: A job folder whose `job.json` holds `{` leaves the other jobs listed by `status` and `resume`, and `prune` still removes the work folder of another closed job.
E3: A full gate on a clone with an uncommitted change exits 0, and `deliver_clone` after the change is reverted asks for a full gate run.
E4: `job_post` with a bounty of infinity or NaN is refused with the message for a bounty that is not positive.
E5: A paid job with a failed merge attempt can be closed; `job_merge` then refuses it, because it is closed, and `prune` with `clones` leaves its clean and delivered clone in place.
E6: A diff with `+++ "b/src/a\tb.py"` and an added comment line gives a comment hit for the file whose name holds a tab.
E7: `prune` with `clones` and a job folder whose `job.json` holds `{` keeps the clean clone of a paid and merged job and names it under `kept`; after that `job.json` is readable again, the same call removes the clone.

```lightjob-context
lightjob/jobs.py#verdict
lightjob/jobs.py#_deliverable
lightjob/jobs.py#deliver_clone
lightjob/jobs.py#_save_delivery
lightjob/jobs.py#gate
lightjob/jobs.py#gate_run
lightjob/jobs.py#status
lightjob/jobs.py#resume
lightjob/jobs.py#prune
lightjob/jobs.py#drafts
lightjob/jobs.py#_number
lightjob/jobs.py#_save_close
lightjob/jobs.py#_preflight
lightjob/server.py#prune_text
lightjob/server.py#status_answer
lightjob/server.py#resume_answer
lightjob/server.py#resume_text
lightjob/judge.py#new_lines
```

```lightjob-scope
lightjob/jobs.py
lightjob/server.py
lightjob/judge.py
README.md
tests/test_state_rules.py
tests/test_lightjob.py
tests/test_server.py
tests/test_resume.py
tests/test_locked_job_writes.py
```

```lightjob-gate
timeout: 600
warm: true
mutants: 8
mutants-budget: 180
max-diff: 600
fast: python -m unittest tests.test_state_rules tests.test_server tests.test_readme tests.test_resume tests.test_resume_cli tests.test_compact_resume_prune tests.test_prune_cli tests.test_deliver_clone tests.test_locked_job_writes -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
