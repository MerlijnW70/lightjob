# Keep unsaved work when pruning worker clones

Why: `job_prune` with `clones` true checks only tracked changes and commits on HEAD, so it deleted a clone that held an untracked file and a commit on another branch, and a clone that was the repository of another open job.

## Requirements

R1: In `lightjob/jobs.py`, `prune(clones=True)` treats a worker clone as removable only when, besides the present conditions, `git status --porcelain --untracked-files=all -- . ":(exclude,glob)**/__pycache__/*.pyc"` run in it with `judge.git_probe` prints nothing. Files that git ignores do not keep a clone, and neither does the bytecode a gate run leaves in a `__pycache__` folder.
R2: A clone is removable only when `git rev-list --count --all --not HEAD --remotes` run in it with `judge.git_probe` prints `0`, so a commit held only by another branch, a tag or the stash keeps the clone.
R3: A clone is removable only when its resolved path is neither equal to nor a parent folder of the `repo` of any stored job in any state, nor of the state directory `self.store.root`. Paths compare with `os.path.normcase` on resolved paths.
R4: A clone for which either probe of R1 or R2 returns `None` is kept.
R5: `prune(clones=True)` returns a key `kept`, a list of `{"job", "path", "why"}`, with one entry for each clone of a paid, merged job that exists, passes the conditions in place before this change, and is kept by R1, R2, R3 or R4. `why` is one of `untracked files`, `commits on another branch, tag or stash`, `holds a job's repository or the state directory`, `git could not read it`. When several apply, the first in the order R3, R4, R1, R2 is given. The key is absent when the list is empty and when `clones` is false, and a dry run reports the same list.
R6: `resume_clone` and its returned keys do not change, and `prune` without `clones` starts no additional git process.
R7: Add `tests/test_prune_keeps_work.py` with a test for each of R1 to R6 and E1 to E4. Existing tests are not changed.

## Edge cases

E1: A clone with one untracked file is kept with `untracked files`, and the file is still there afterwards.
E2: A clone whose only other content is an untracked `src/__pycache__/app.cpython-313.pyc` is removed, and a clone with an untracked `src/__pycache__/keep.txt` is kept with `untracked files`.
E3: A clone with a stash entry, and a clone with one commit on a branch that is not checked out, are both kept with `commits on another branch, tag or stash`.
E4: A clone that is the `repo` of a second job is kept with `holds a job's repository or the state directory`, whether that second job is open or paid.

```lightjob-context
lightjob/jobs.py#prune
lightjob/jobs.py#resume_clone
lightjob/jobs.py#clone_record
lightjob/judge.py#git_probe
tests/test_prune_cli.py#make_worker_clone
tests/test_prune_cli.py#finish_job_with_clone
```

```lightjob-scope
lightjob/jobs.py
tests/test_prune_keeps_work.py
```

```lightjob-gate
timeout: 600
warm: true
mutants: 8
mutants-budget: 180
max-diff: 300
fast: python -m unittest tests.test_prune_keeps_work tests.test_prune_cli tests.test_fast_prune tests.test_clone_check -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
