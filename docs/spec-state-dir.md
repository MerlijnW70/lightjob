# A state directory that does not depend on where the server starts
Why: started without `--dir`, lightjob keeps its ledger in `./.lightjob` of whatever directory its client starts it in; under Antigravity that was the program's own directory, where an update or reinstall can delete every job without a word.

## Requirements
R1: Without `--dir`, the state directory is the environment variable `LIGHTJOB_DIR` when it is set and not empty, else `.lightjob` in the user's home directory (`Path.home()`). An explicit `--dir` wins over both; a relative `--dir` is taken from the working directory, as today.
R2: At start the server writes one line to stderr naming the absolute state directory and where it came from (`--dir`, `LIGHTJOB_DIR` or `home`); stdout carries only the protocol, as today.
R3: `--help` describes the default as in R1.
R4: Tests start the server as a process: without `--dir` and without `LIGHTJOB_DIR`, with the home directory pointed at a temporary directory (both `HOME` and `USERPROFILE`), a posted job lands under `<home>/.lightjob`; with `LIGHTJOB_DIR` set it lands there; with `--dir` and `LIGHTJOB_DIR` both set it lands under `--dir`; the stderr line names the directory and its source each time; the first stdout line is a valid JSON-RPC answer.
R5: No existing test changes.

```lightjob-context
lightjob/server.py#main
lightjob/server.py#serve
```

```lightjob-scope
lightjob/server.py
tests/test_state_dir.py
docs/spec.md
```

```lightjob-gate
warm: true
fast: python -m unittest tests.test_state_dir -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
