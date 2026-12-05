# Suite and store robust under load on Windows
Why: with the CPU busy, 3 of 15 suite runs failed: WinError 32 in `write_atomic` (os.replace on a file another process holds) and git "unable to write file .git/objects/...: Permission denied" in test repositories.

## Requirements
R1: `write_atomic` retries `os.replace` on PermissionError (WinError 5 and 32) for up to 2 s with short back-off, then raises the last error. Other errors raise at once.
R2: Find the cause of the git object write failures in tests: whether two tests or threads write the same repository, or a reader (another git process) holds the file. Fix the cause where it is in this repository; if it is outside (antivirus, indexer), retry the git command in the test helper only for that error, at most 3 times, and say so in notes.md.
R3: Proof under load: 30 consecutive green runs of `python -m unittest discover -s tests -q` while a CPU load runs beside them (for example `python -c "while True: pass"` in one process per core minus one). Report the failures seen before the fix and the 30-run result.
R4: Tests for R1: a replace that fails twice with PermissionError then succeeds writes the file; one that keeps failing raises after the time limit.
R5: The suite stays under 12 s on an idle machine.

```lightjob-context
lightjob/store.py#write_atomic
tests/test_lightjob.py#git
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
