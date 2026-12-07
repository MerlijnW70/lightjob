# Support pytest in Python mutation testing
Why: `lightjob/mutants.py` only recognizes `python -m unittest` gate commands, skipping Python mutation testing completely on repositories that run `pytest` or `python -m pytest`. Supporting `pytest` in `mutants.py` and `mutharness.py` brings the same coverage-guided, parallel, per-test-timed mutation testing to pytest suites without adding any dependency to lightjob itself.

## Requirements
R1: In `lightjob/mutants.py`, add `test_command(commands)` (searching `commands` in reverse, split by `split_parts`) that recognizes both `<python> -m unittest <args...>` (returning `("unittest", exe, argv)`) and either `<python> -m pytest <args...>` or `<pytest-exe> <args...>` where `basename_of(words[0])` matches `pytest(\.exe)?` case-insensitively (returning `("pytest", exe, argv)`). For a standalone `pytest` executable path (such as `.venv\Scripts\pytest.exe` or `.venv/bin/pytest`), `resolve_python` locates the sibling Python executable in the same directory (`python.exe`/`python`/`python3`) when present, else falls back to `sys.executable`. Keep `unittest_command` and `unittest_args` backwards-compatible.
R2: In `lightjob/mutants.py`, `mutation_check` uses `test_command(gate.commands)` (when `None`, skips with `"the gate has no python -m unittest or pytest command"`) and passes `"runner": runner` (`"unittest"` or `"pytest"`) in the `list`, `cover`, and `run` harness requests.
R3: In `lightjob/mutharness.py`, support `request.get("runner", "unittest") == "pytest"` across `list`, `cover`, and `run`:
- `list`: runs `pytest.main(["--collect-only", "-q", "-p", "no:cacheprovider", *argv], plugins=[...])` to collect test `nodeid`s.
- `cover`: attaches `Recorder` (`monitoring` or `settrace`) and a pytest plugin switching `recorder.switch(item.nodeid)` around each test call, recording per-test durations, failed `nodeid`s, and line hits.
- `run`: installs `MutantFinder(request["target"], source)` into `sys.meta_path` before invoking `pytest.main(["-x", "-q", "--no-header", "-p", "no:cacheprovider", *request["tests"]], plugins=[...])` with the same per-test timeout watchdog (`os._exit(3)` writing timeout JSON) and returns `{"ran", "failures", "missing", "killed"}`.
R4: Add tests in `tests/test_mutants_pytest.py` verifying R1 (`test_command` on `pytest`, `python -m pytest`, Windows `.venv\Scripts\pytest.exe`, `.venv/bin/pytest`, and `resolve_python` sibling resolution), R2, and R3 (end-to-end `MutantJobCase` with a `python -m pytest` gate verifying killed, survived, and uncovered mutants, plus a hanging mutant killed by timeout).

## Edge cases
E1: A gate containing both `python -m unittest` and `pytest` selects the last matching command in `gate.commands`.
E2: A `pytest` gate with a failing baseline skips mutation with `"baseline failing"` and lists the failing nodeid in `coverage["failed"]`.

```lightjob-context
lightjob/mutants.py#unittest_command
lightjob/mutants.py#resolve_python
lightjob/mutants.py#mutation_check
lightjob/mutharness.py#main
```

```lightjob-scope
lightjob/mutants.py
lightjob/mutharness.py
tests/test_mutants.py
tests/test_mutants_pytest.py
```

```lightjob-gate
timeout: 900
warm: true
fast: python -m unittest tests.test_mutants_pytest tests.test_mutants_venv tests.test_mutants -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
