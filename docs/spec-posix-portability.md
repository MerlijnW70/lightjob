# Fix Linux and macOS portability in merging, mutants, and tests

Why: Running the full 762-test suite on Linux (WSL Python 3.12.3) exposed POSIX `remove_tree` parent-directory permission handling, backslash path resolution in `resolve_python`, and Windows-specific assumptions in several test files.

## Requirements

R1: In `lightjob/merging.py`, update `long_path(path)` to use `os.path.realpath(raw)` instead of `str(Path(raw).resolve())`, and update `_retry_remove(func, target, exc)` so that on `PermissionError` it chmods `target` (`stat.S_IRWXU` for directories, `stat.S_IWUSR` for files) and on POSIX (`os.name != "nt"`) also chmods the existing parent directory `os.path.dirname(target)` to `stat.S_IRWXU` before retrying `func(target)`.
R2: In `lightjob/mutants.py`, in `resolve_python(exe, clone, env)`, normalize backslashes to forward slashes (`exe.replace("\\", "/")`) when constructing `candidate = Path(...)` on non-Windows (`os.name != "nt"`) so relative Windows-style venv paths resolve on POSIX too.
R3: Fix cross-platform test bugs without using skipped tests:
- `tests/test_audit_core.py`: use `contextlib.nullcontext()` instead of `mock.nullcontext()`.
- `tests/test_fast_prune.py`: avoid instantiating `Path` while `lightjob.merging.os.name` is patched to `"nt"` (compute paths before patching `os.name`, and patch `lightjob.merging.os.path.realpath` for the UNC test).
- `tests/test_audit_merge_inspect.py`: in `RemoveTreeTests`, trigger genuine `PermissionError` on POSIX by making the parent directory read-only (`0o555`) while keeping `os.chmod(item, stat.S_IREAD)` on Windows, and restore permissions in `finally`.
- `tests/test_judge_background.py`: in `test_the_child_starts_detached_and_falls_back_without_breakaway`, use `Counter(fail=1 if os.name == "nt" else 0)` since POSIX `child_options()` has 1 option (`start_new_session: True`).
- `tests/test_merge.py`: use `shlex.quote(sys.executable)` instead of hardcoded `python` in `HOLD_HOOK`, and on POSIX (`os.name != "nt"`) test the retry/restore paths deterministically without relying on Windows mandatory open-file locks.
R4: Add `.github/workflows/ci.yml` running `python -m compileall -q lightjob tests` and `python -m unittest discover -s tests -q` across `ubuntu-latest`, `macos-latest`, and `windows-latest` with Python 3.12 and `pytest` installed.

## Edge cases

E1: On POSIX, `merging.remove_tree` removes a read-only directory (`0o555`) containing a read-only file (`0o444`) cleanly and returns `None`.
E2: `merging.long_path` works on POSIX when `lightjob.merging.os.name` is patched to `"nt"` without raising `NotImplementedError`.
E3: `mutants.resolve_python(r".venv\Scripts\pytest.exe", clone, {})` resolves the sibling `python.exe` on both Windows and POSIX.

```lightjob-context
lightjob/merging.py#long_path
lightjob/merging.py#_retry_remove
lightjob/mutants.py#resolve_python
```

```lightjob-scope
lightjob/merging.py
lightjob/mutants.py
tests/test_audit_core.py
tests/test_fast_prune.py
tests/test_audit_merge_inspect.py
tests/test_judge_background.py
tests/test_merge.py
.github/workflows/ci.yml
```

```lightjob-gate
timeout: 300
warm: true
mutants: 6
mutants-budget: 120
max-diff: 250
fast: python -m unittest tests.test_audit_core tests.test_fast_prune tests.test_audit_merge_inspect tests.test_judge_background tests.test_merge tests.test_mutants_pytest tests.test_mutants_venv -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
