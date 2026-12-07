# Prune clean merged worker clones with --prune --clones
Why: `--prune` removes finished judge `work/` and `warm/` directories inside the state folder, but worker clones recorded in `clone.json` accumulate on disk after jobs are paid and merged. Adding an opt-in `--clones` flag to `--prune` safely removes only clean, fully delivered worker clones of paid jobs whose merge is complete.

## Requirements
R1: Extend `Lightjob.prune(dry_run=False, clones=False)` in `lightjob/jobs.py`. If `not isinstance(clones, bool)`, raise `LightjobError("clones must be true or false")`. When `clones` is False, behavior is unchanged. When `clones` is True, for every job where `self.state(job) == "paid"` and `not job.get("merge_due", False)`, inspect `info = self.resume_clone(job, "paid")`. A worker clone is eligible only when `info is not None`, `info["exists"]` is True, `info["dirty"] is False`, `info["undelivered"] == 0`, `not same_path(info["path"], job["repo"])`, and its normalized resolved path has not already been seen during this prune call. For each eligible clone, sum `st_size` of regular non-symlink files inside it, and unless `dry_run` is True remove it with `self.remove_tree(Path(info["path"]))`; record under `pruned` with `"kind": "clone"` (or under `errors` on failure).
R2: Extend `server.prune_text(app, dry_run=False, clones=False)` and `server.print_prune(root, dry_run, stdout, clones=False)` to forward `clones` to `app.prune(dry_run=dry_run, clones=clones)`.
R3: Add `--clones` to `server.main` parser. Refuse `--clones` without `--prune` with `parser.error("--clones needs --prune")`. When `--prune` is set, pass `clones=args.clones` to `print_prune`.
R4: Add tests in `tests/test_prune_cli.py` verifying R1, R2, R3, E1, and E2:
- Clean, delivered, paid+merged worker clone is reported by `--prune --clones --dry-run` and deleted by `--prune --clones`, while `--prune` alone leaves the worker clone intact.
- Dirty worker clones, worker clones with undelivered commits, paid jobs with `merge_due=True`, closed jobs, and clones pointing to `job["repo"]` itself are never deleted.
- Non-boolean `clones` raises `LightjobError("clones must be true or false")`.
- `--clones` without `--prune` exits with status 2.

## Edge cases
E1: If two paid jobs point to the same worker clone path in `clone.json`, the clone is counted and pruned at most once.
E2: A worker clone whose path equals `job["repo"]` is never pruned even if clean and paid.

```lightjob-context
lightjob/jobs.py#prune
lightjob/jobs.py#resume_clone
lightjob/server.py#prune_text
lightjob/server.py#main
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
