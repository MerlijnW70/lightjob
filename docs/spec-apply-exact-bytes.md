# Apply deliveries byte for byte and finish merges that are already in

Why: `git am` without `--keep-cr` strips carriage returns, so an edit to a committed CRLF file fails to apply and a new CRLF file is judged and merged as LF; and `job_merge` raises `StopIteration` when the repository already holds the work.

## Requirements

R1: Every `git am` that applies patches, in `judge_delivery` of `lightjob/judge.py` and in both calls of `apply_patches` in `lightjob/merging.py`, gets the option `--keep-cr`.
R2: `reset_warm_clone` in `lightjob/judge.py` runs `git clean -ffdx --quiet` instead of `git clean -fdx --quiet`, followed by the same `-e` words, so an untracked nested git repository does not survive into the next judging. In `tests/test_lightjob.py` the one expected string `git clean -fdx --quiet -e target/` becomes `git clean -ffdx --quiet -e target/`; nothing else in that file changes.
R3: In `tested` of `lightjob/merging.py`, when the patches apply on HEAD without making a commit because HEAD already holds them, the merge commands still run in the clone. When they pass and the HEAD of the repository has not moved, the record gets `merged` true, `already_applied` true and `head` equal to `base`, and no `git am` runs in the repository. The key `already_applied` is absent from every other record.
R4: When a merge command fails in the case of R3, the record has `merged` false and the same `failed` text as any other merge.
R5: Add `tests/test_apply_exact_bytes.py` with a test for each of R1 to R4 and E1 to E4.

## Edge cases

E1: With `core.autocrlf` false, a delivery that edits one line of a committed CRLF file passes `apply`, and the judged file equals the worker's file byte for byte.
E2: With `core.autocrlf` false, a delivery that adds `src/new.bat` with CRLF line ends is judged and merged with those CRLF line ends.
E3: A paid job whose commits were pulled into the repository by hand merges with `already_applied` true, and `job_resume` no longer lists it.
E4: A delivery of two patches of which HEAD already holds the first merges the second and has no `already_applied` key.

```lightjob-context
lightjob/judge.py#judge_delivery
lightjob/judge.py#reset_warm_clone
lightjob/merging.py#apply_patches
lightjob/merging.py#tested
lightjob/merging.py#apply_to_repo
lightjob/merging.py#merge_delivery
tests/test_deliver_clone.py#CloneCase
tests/test_lightjob.py#JobCase
```

```lightjob-scope
lightjob/judge.py
lightjob/merging.py
tests/test_lightjob.py
tests/test_apply_exact_bytes.py
```

```lightjob-gate
timeout: 600
warm: true
mutants: 8
mutants-budget: 180
max-diff: 300
fast: python -m unittest tests.test_apply_exact_bytes tests.test_merge tests.test_audit_merge_inspect tests.test_warm_cleanup -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
