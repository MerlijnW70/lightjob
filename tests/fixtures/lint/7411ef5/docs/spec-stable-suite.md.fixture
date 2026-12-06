# A suite that passes every time on Windows
Why: on this Windows machine the whole suite failed 2 runs in 8 at commit 0d1e16a, each time in another test (`git add -A`: "unable to write new index file"; `git am` in a test repository: "local changes would be overwritten"), while every run alone passes. A gate that fails at random makes the judge's verdict depend on luck, and `job_merge` and `repeat` lose their point.

## Requirements
R1: The whole suite passes 10 runs in 10 under the gate's `repeat` check below on this machine, with no test skipped, removed or weakened: every assertion of every existing test still holds.
R2: The cause is fixed where it lies, not hidden by retrying whole tests: each failing git step is found (notes.md names each one, with the error it gave and why it happened), and fixed in the test helpers or in lightjob's code, whichever does the failing step. A retry is allowed only around a single git command and only on Windows' access errors, as `judge.retried` does.
R3: When lightjob's own code changes, the change is what makes `job_judge`, `job_merge` or `job_gate` safe against the same failure in real use, and a test shows it.
R4: notes.md gives, from runs made one after the other on this machine, the failures in 10 runs of the whole suite at the base commit and at the delivery.
R5: The suite takes at most 2 s longer than at the base commit, both measured the same way on the same machine one after the other; notes.md gives both times.

```lightjob-context
lightjob/judge.py#retried
lightjob/judge.py#git
lightjob/merging.py#run_git
lightjob/merging.py#tested
```

```lightjob-scope
lightjob/**
tests/**
docs/spec.md
```

```lightjob-gate
timeout: 600
warm: true
repeat: 10
fast: python -m unittest tests.test_merge -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
