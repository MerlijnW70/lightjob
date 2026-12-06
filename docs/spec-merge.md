# job_merge: bring a passed delivery into the repository, and prove the whole suite still passes
Why: blendo jobs 45 and 47 each passed their own gate, but once both were applied to the repository the `ink` server stopped at start: job 45's gate never ran job 47's tests. In lightjob, removing two old specs broke two tests that read them. Applying patches by hand and running nothing afterwards lets such breaks reach the user first.

## Requirements
R1: A new tool `job_merge` with `job`. It is refused for a closed job, and unless the job's latest delivery has a passing verdict whose `delivery_sha256` equals the delivery's, and the delivery's tar hashes to it again now; paid jobs may be merged. The message names the job and what failed.
R2: `job_merge` clones the job's repository at its current `HEAD` (not the pinned commit) into a fresh, not warm, directory, applies the delivery's `patches/` there with `git am -3`, and runs the merge commands there with the `sibling`, `timeout` and `lightjob-env` of the delivery's spec version, whose text is checked against that version's `commit_sha256`; `repeat`, `mutants` and `keep` do not apply. Only `patches/` is applied: `evidence/` and other delivered files never reach the repository.
R3: The merge commands are those of an optional fenced block `lightjob-merge` in that spec version, one command a line; without it they are the gate's commands. `job_brief` shows the current version's merge commands.
R4: Only when the patches apply and every merge command exits 0, and the repository's `HEAD` still equals the cloned `HEAD` and R6 still holds, does `job_merge` apply the same patches to the repository itself with `git am -3`, committing with the repository's own git identity; afterwards the tree of its `HEAD` must equal the tested clone's tree, or the apply is undone.
R5: Whenever the patches do not apply, a command fails or times out, `HEAD` moved, there is no git identity, or the apply to the repository fails or is undone, the repository is left as it was: same branch and `HEAD`, the same `git status --porcelain` output byte for byte, and no `rebase-apply` left behind. The result names what failed.
R6: `job_merge` refuses, changing nothing, when `git rev-parse --git-path` shows `rebase-apply`, `rebase-merge`, `MERGE_HEAD` or `CHERRY_PICK_HEAD`; when the index differs from `HEAD`; or when the working tree has changes (untracked files included) in a path the patches touch or create, compared case-insensitively when `core.ignorecase` is true. Unstaged changes in other paths are kept and listed in the result as `untested_local_changes`.
R7: The result is returned and recorded on the job: `merged` true or false, the repository's new `HEAD`, each command's exit code, time, log path and log sha256, and `untested_local_changes`. job_status with `job` shows every attempt; a job merged once refuses a second `job_merge`, giving the merged `HEAD`.
R8: The merge clone is removed afterwards, read-only files included; a removal that fails is reported, not raised.
R9: The tool count in `tests/test_server.py` and in `server.py`'s unknown-tool message (now `twelve`), and the exact tool-name list of the tools/list test in `tests/test_lightjob.py`, are updated for the new tool; no other existing test changes. Ledgers written before this change load and behave as before.
R10: Tests: R1-R9 and E1-E2, including a merge that passes; a `lightjob-merge` command that fails, repository untouched; a conflicting patch, untouched; a dirty touched path refused, also with different case on Windows; a dirty untouched path kept and listed; `HEAD` moved between test and apply, untouched; a `git am` already in progress refused and left as it was; a delivery tar changed after the verdict refused; and an apply that fails in the repository itself after the clone passed (a failing `applypatch-msg` hook), repository restored.
R11: The suite takes at most 3 s longer than at the base commit, both measured the same way on the same machine one after the other; notes.md gives both times.

## Edge cases
E1: A repository whose `HEAD` moved since the pinned commit, with patches that still apply: merged on top of the new `HEAD`.
E2: A `lightjob-merge` block with no command (it parses to an empty list) → refused by the shared spec validation, naming the block.

```lightjob-context
lightjob/jobs.py#pay
lightjob/jobs.py#status
lightjob/jobs.py#brief
lightjob/judge.py#prepare_clone
lightjob/judge.py#prepare_siblings
lightjob/judge.py#run_gate_command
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
