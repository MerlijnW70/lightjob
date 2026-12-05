# lightjob job: judge in a warm clone, so a judge round takes seconds

lightjob (this repository, commit b1f5d8b) judges every delivery in a fresh `git clone --shared`. For a Rust project such as grit, that means a cold build of several minutes or longer on every round. Rounds must stay seconds to minutes, so the judge has to reuse one warm clone and one build directory per job.

## Requirements

- An optional fenced block `lightjob-env` in the spec, with one `NAME=value` per line. Every gate command runs with these variables added to its environment, for example `CARGO_TARGET_DIR=C:/builds/grit`. An empty value is allowed. A malformed line makes `job_judge` refuse with a message naming the line.
- An optional line `warm: true` in the `lightjob-gate` block. With it, the judge keeps one clone per job, at `jobs/<id>/warm/clone`, made on the first judge run. Each later run resets it to the pinned commit before applying the delivery, using `git am --abort` (ignore its failure), `git checkout --force --detach <commit>` and `git clean -fdx -e <paths kept>`. Only the clone's working tree is reset: a build directory inside it that matches a `keep:` line in the gate block (glob, one per line, for example `keep: target/`) survives the clean. Without `warm: true`, nothing changes: every run uses a fresh clone, as now.
- An optional `sibling: <name>=<path>@<commit>` line in the gate block clones that repository next to the clone (as `../<name>`) at that commit, once for a warm clone. Grit needs this for `../simdr`. The judge report lists the siblings and their commits.
- The report records for each run whether the clone was warm (reused) or fresh, and the reset commands with their exit codes.
- The `Deviations` section: a line that, ignoring case, punctuation and spaces, reads `none` or `no deviations` becomes no open item. Every other line still does.
- Tests, in `tests/`, cover:
  - a warm job judged twice, where the second run reuses the clone and a file inside a `keep:` path survives while an untracked file outside it is removed;
  - a delivery whose patch fails, followed by a good one in the same warm clone, which applies cleanly;
  - a `lightjob-env` variable seen by a gate command;
  - a malformed env line, which is refused;
  - a sibling repository present at the right commit;
  - `None.` under Deviations, which gives no item, while `Changed X.` still does.
- No quick fixes: no skipped tests, no special cases for tests, no TODOs. What cannot be done properly goes under "Deviations" in `notes.md`.

## Scope

```lightjob-scope
lightjob/**
tests/**
README.md
```

## Gate

```lightjob-gate
python -m compileall -q lightjob tests
python -m unittest discover -s tests -v
```

## Deliver

- A directory with `patches/` (`git format-patch b1f5d8b..HEAD`), `notes.md` and `gate.log`.
- Hand it in with lightjob's own `job_deliver` on the job the judge names, or announce its path.
