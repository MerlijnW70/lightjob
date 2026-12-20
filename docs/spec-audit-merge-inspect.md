# Harden merge cleanup, restore, and diff inspection

Why: `merging.remove_tree` can raise uncaught `OSError` during `os.chmod` outside its `try` block, `merging.restore` clobbers local files when `touched` is empty, `merging.apply_to_repo` ignores `git reset` failure, and `inspecting.split_sections` crashes on quoted `diff --git` headers or filenames containing ` b/`.

## Requirements

R1: In `lightjob/merging.py`, wrap the entire `os.walk` / `os.lstat` / `os.chmod` / `shutil.rmtree` sequence in `remove_tree` inside `try ... except OSError as exc:` so any `OSError` returns `f"cannot remove {path}: {exc}"` instead of raising.
R2: In `lightjob/merging.py`, guard `restore(repo, head, touched)` so that when `touched` is empty it runs `git am --abort` and returns without calling `git ls-tree` or `git checkout`.
R3: In `lightjob/merging.py`, in `apply_to_repo`, check the return code of `run_git(["reset", "--quiet", "--keep", head], repo)` when `applied != tree`; when `reset` exits non-zero, include the reset failure output in the returned error string instead of claiming the apply was undone.
R4: In `lightjob/inspecting.py`, parse `diff --git` headers in `split_sections` without crashing on quoted paths (such as `diff --git "a/foo bar" "b/foo bar"` with C-style escapes) or paths containing ` b/`; fall back to the `+++ b/...` or `--- a/...` line inside the section when needed, and skip malformed sections that yield no path.
R5: Add `tests/test_audit_merge_inspect.py` with unit tests covering R1 through R4 and E1 through E3 without adding extra subprocess overhead.

## Edge cases

E1: `remove_tree` catches permission errors raised by `os.chmod` or `os.lstat` and returns `"cannot remove ..."` cleanly.
E2: `restore(repo, head, [])` leaves dirty tracked files in `repo` untouched.
E3: `split_sections` extracts the unquoted destination path for `diff --git "a/dir/has space.py" "b/dir/has space.py"` and for `diff --git a/x b/y.py b/x b/y.py` where `+++ b/x b/y.py` is present.

```lightjob-context
lightjob/merging.py#remove_tree
lightjob/merging.py#restore
lightjob/merging.py#apply_to_repo
lightjob/inspecting.py#split_sections
```

```lightjob-scope
lightjob/merging.py
lightjob/inspecting.py
tests/test_audit_merge_inspect.py
```

```lightjob-gate
timeout: 300
warm: true
mutants: 8
mutants-budget: 120
max-diff: 300
fast: python -m unittest tests.test_audit_merge_inspect tests.test_merge tests.test_inspect -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
