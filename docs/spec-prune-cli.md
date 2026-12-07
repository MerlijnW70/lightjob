# Prune finished judge work directories from the command line
Why: `job_judge` leaves every `jobs/<id>/work/<round>-...` directory on disk after a job is paid or closed, accumulating tens of megabytes of stale clones and unpacked patches. `Lightjob.prune` and `python -m lightjob --prune [--dry-run]` remove only finished judge work trees without touching audit history (`job.json`, `reports/`, `deliveries/`, `logs/`, `ledger.json`).

## Requirements
R1: `Lightjob.prune(dry_run=False)` scans every job id in `self.store.job_ids()` (returning a zeroed result without creating the state directory when it does not exist). If `not isinstance(dry_run, bool)`, raise `LightjobError("dry_run must be true or false")`. A job is eligible only when `self.state(job) in ("paid", "closed")` and not paused (`not (job.get("closed") or {}).get("paused")`). For each eligible job, inspect `jobs/<id>/work` and `jobs/<id>/warm` when they exist as directories, sum `st_size` of regular non-symlink files inside each, and unless `dry_run` is True remove each directory with `self.remove_tree(path)`. Record each removed (or would-remove) directory as `{"job": id, "kind": "work"|"warm", "path": str(path), "bytes": int}` in `pruned`, and any failed removal as `{"job": id, "path": str(path), "error": failure}` in `errors` (failed removals are not added to `pruned`). Return `{"dry_run": dry_run, "jobs": <distinct job count in pruned>, "dirs": len(pruned), "bytes": <sum of bytes in pruned>, "pruned": pruned, "errors": errors}`.
R2: `server.prune_text(app, dry_run=False)` returns `(text, had_errors)` from `app.prune(dry_run=dry_run)`. When `dirs == 0` and `errors == []`, `text` is `"lightjob: nothing to prune (state <root>).\n"`. Otherwise the first line is `"lightjob: would prune <dirs> dir(s) across <jobs> job(s), <bytes> bytes (state <root>).\n"` when `dry_run` is True or `"lightjob: pruned <dirs> dir(s) across <jobs> job(s), <bytes> bytes (state <root>).\n"` when False, followed by `"error <job> <path>: <error>\n"` for each item in `errors`. `had_errors` is `bool(errors)`.
R3: `python -m lightjob [--dir <state>] --prune [--dry-run]` runs `prune_text(Lightjob(root), dry_run=args.dry_run)`, writes `text` to `stdout` encoded with `errors="replace"`, writes nothing to `stderr` (before `main` writes its state-directory line), speaks no MCP, and returns without error when `had_errors` is False or calls `sys.exit(1)` when `had_errors` is True. `--dry-run` without `--prune` is refused by `parser.error`; `--prune` combined with `--resume`, `--repo`, or `--judge-one` is refused by `parser.error`.
R4: Tests in `tests/test_prune_cli.py` verify R1 (paid and non-paused closed jobs pruned; open, failed, judging, and paused jobs untouched; `job.json`, `reports/`, `deliveries/`, `logs/`, `ledger.json` preserved; `dry_run=True` deletes nothing and reports exact bytes/counts; non-boolean `dry_run` raises `LightjobError`; removal failure goes to `errors` and exits 1 in CLI; non-existent state dir returns zeroed result and is not created), R2 and R3 through `server.main` with captured stdout/stderr (empty stderr), invalid flag combinations, and a real `python -m lightjob --dir <state> --prune` subprocess run.

## Edge cases
E1: Read-only files inside `work/` (such as `.git/objects` on Windows) are removed cleanly via `self.remove_tree`.
E2: A non-existent state directory prints `"lightjob: nothing to prune (state <root>).\n"`, exits 0, and is not created.

```lightjob-context
lightjob/jobs.py#_free_warm
lightjob/jobs.py#state
lightjob/server.py#main
lightjob/server.py#print_resume
```

```lightjob-scope
lightjob/jobs.py
lightjob/server.py
tests/test_prune_cli.py
```

```lightjob-gate
timeout: 900
warm: true
fast: python -m unittest tests.test_prune_cli tests.test_server -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
