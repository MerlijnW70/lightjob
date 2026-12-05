# Judge measures flakiness: repeat the gate under load
Why: job 19 passed job_judge, but a judge-side rerun of the suite 10 times beside 31 busy processes found one failure. The judge must find that itself.

## Requirements
R1: A gate line `repeat: <n>` (n from 2 to 50) makes job_judge run the last gate command n times in the warm clone after the normal gate passed. Without it, nothing changes.
R2: A gate line `load: <k>` (k from 0 to 256, or `auto` for cpu_count minus 1) runs k busy processes beside the repeated runs and stops them afterwards, also when a run fails or times out. Default 0.
R3: The report gets `checks.repeat`: n, load, runs, failed, and the wall time of each run in seconds. Any failed run fails the check, and the check's detail holds the last 20 lines of the first failing run's output.
R4: The repeated runs share the gate's timeout: each run gets the gate timeout, and the whole check stops at n times that.
R5: job_verdict refuses a pass when `checks.repeat` failed, as for the other checks.
R6: Tests: a gate whose last command fails one run in three (a counter file in the clone) with `repeat: 6` fails the check and reports the failing output; a stable command with `repeat: 3` and `load: 2` passes and leaves no busy process running; a bad value of either line is refused at job_post.
R7: The suite stays under 12 s on an idle machine.

## Edge cases
E1: the normal gate fails: no repeat runs, `checks.repeat` absent.
E2: `repeat:` with `fast:` in the same gate: the repeat runs the last full gate command, not the fast one.

```lightjob-context
lightjob/judge.py#parse_spec
lightjob/judge.py#judge_delivery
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
