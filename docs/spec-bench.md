# Move the speed measurement out of the gate
Why: every judge round of lightjob runs the speed test, about 90 s of a 128 s gate; rounds must stay fast.

## Requirements
R1: `tests/test_speed.py` moves to `bench/test_speed.py` and keeps measuring the same thing with the real gate.
R2: `python -m unittest discover -s tests` no longer runs the speed measurement. `python -m unittest discover -s bench -t .` runs it and prints the same line as before.
R3: The copy that the speed measurement judges leaves out `bench/`, and no longer needs to leave out anything under `tests/`.
R4: Nothing under `tests/` skips, filters or disables a test to achieve R2. The measurement simply is not in `tests/`.

## Edge cases
E1: the bench run on a fresh clone → passes, and asserts that the check stays under 60 s, as before.

```lightjob-scope
tests/**
bench/**
lightjob/**
```

```lightjob-gate
warm: true
python -m compileall -q lightjob tests bench
python -m unittest discover -s tests -v
```
