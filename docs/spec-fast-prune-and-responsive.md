# Make remove_tree, prune, and MCP serve fast and responsive

Why: `merging.remove_tree` walks every file calling `os.lstat` and `os.chmod` before `shutil.rmtree` and fails on >260-char Windows paths, `Lightjob.prune` uses slow `Path.rglob` + `stat` calls and has no time budget for MCP calls, and `server.serve` blocks `ping` and `tools/list` behind long-running `tools/call` requests.

## Requirements

R1: In `lightjob/merging.py`, add `long_path(path)` (on `os.name == "nt"`, converts resolved absolute paths to `\\?\` or `\\?\UNC\` extended-length paths unless already prefixed; unchanged on POSIX) and `tree_bytes(path)` (iterative `os.scandir` summing `entry.stat(follow_symlinks=False).st_size` for regular non-symlink files, catching `OSError` on unreadable entries). Rewrite `remove_tree(path)` to call `shutil.rmtree` on `long_path(path)` with an error callback (`onexc` on Python >= 3.12, `onerror` on Python 3.11) that runs `os.chmod(target, stat.S_IWUSR)` and retries `func(target)` only when `PermissionError` occurs, removing the upfront `os.walk` pass while still returning `f"cannot remove {path}: {exc}"` on `OSError`.
R2: In `lightjob/jobs.py`, replace `rglob("*")` size loops in `_free_warm` and `prune` with `merging.tree_bytes`. Add optional `budget=None` to `Lightjob.prune(dry_run=False, clones=False, budget=None)` (must be `None` or a positive number, else raise `LightjobError`). When `budget is not None` and elapsed monotonic time reaches `budget` before all eligible target directories are processed, stop early and include `"stopped": True` and `"remaining": <count of unprocessed eligible target dirs>` in the result; omit `"stopped"` and `"remaining"` when all targets finish.
R3: In `lightjob/server.py`, define `PRUNE_BUDGET = 60` and pass `budget=PRUNE_BUDGET` from `call_tool` when invoking `job_prune` (CLI `prune_text` keeps `budget=None`). In `serve(app, stdin, stdout)`, protect `stdout` writes with a `threading.Lock` and dispatch `tools/call` messages sequentially on a dedicated FIFO worker thread so `ping`, `tools/list`, and `initialize` respond immediately without waiting behind slow `tools/call` runs; wait for the worker thread to drain all queued requests before `serve` returns on EOF.
R4: Add `tests/test_fast_prune.py` verifying R1 through R3 and E1 through E4 without adding unnecessary subprocess overhead, and update `RemoveTreeTests` in `tests/test_audit_merge_inspect.py` to match the lazy `onexc`/`onerror` `chmod` behavior (no upfront `os.walk`/`lstat`/`chmod` on writable files).

## Edge cases

E1: `remove_tree` deletes directories containing read-only files without calling `os.walk`, and returns `"cannot remove ..."` on unrecoverable `OSError`.
E2: `tree_bytes` ignores symlinks and returns `0` for an empty or unreadable directory.
E3: `prune(budget=0)` and `prune(budget=True)` raise `LightjobError`; a tight `budget` stops early with `"stopped": True` and `"remaining" >= 1`, and a completed prune has neither key.
E4: In `server.serve`, a `ping` request sent right after a blocking `tools/call` receives its JSON-RPC response before the `tools/call` finishes, and all queued responses are flushed before `serve` returns.

```lightjob-context
lightjob/merging.py#remove_tree
lightjob/jobs.py#_free_warm
lightjob/jobs.py#prune
lightjob/server.py#call_tool
lightjob/server.py#serve
```

```lightjob-scope
lightjob/merging.py
lightjob/jobs.py
lightjob/server.py
tests/test_audit_merge_inspect.py
tests/test_fast_prune.py
```

```lightjob-gate
timeout: 300
warm: true
mutants: 8
mutants-budget: 180
max-diff: 350
fast: python -m unittest tests.test_fast_prune tests.test_prune_cli tests.test_merge tests.test_server tests.test_audit_merge_inspect tests.test_audit_core -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
