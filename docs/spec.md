# lightjob: a minimal MCP server for small build jobs with a strict judge

One developer hands small, written build jobs to AI workers, judges each delivery strictly and fast, and pays (in a local ledger) only for work that passes. lightjob is that loop and nothing more: Python 3.11+ standard library only, one stdio MCP server, state in plain JSON files.

## The loop

1. `job_post` pins a spec: a markdown file inside a git repository at a commit. The job keeps the spec's sha256 and the repository path, the commit, and a bounty.
2. A worker builds and calls `job_deliver` with a directory holding `patches/` (git format-patch output), `notes.md` and logs. lightjob copies it into the job's store, makes a tar and keeps its sha256. A delivery can never change after it is made. A new round is a new delivery. Instead of `dir`, a worker may give `clone` (its git clone holding the job's current spec version commit) with `notes`, never both and never neither: lightjob writes `patches/` with `git format-patch <that commit>..HEAD`, `notes.md` from `notes` and `gate.log` into a fresh directory and delivers it exactly as a `dir` delivery, recording `clone` and `head`. It refuses, changing nothing, when `HEAD` is the base commit, a tracked file has uncommitted changes (at most 10 named), no `job_gate` with `full=true` ran on that clone at its current `HEAD`, or `notes` is empty or has no `## Deviations` heading. `job_gate` with `full=true` keeps each run under `jobs/<id>/gates/<k>/`: its logs and `run.json` with the clone's path, its `HEAD`, the time and each command's exit code; `gate.log` is the latest such run on that clone at its current `HEAD`, each command headed by `$ <command>` and `[exit code <n>]`.
3. `job_judge` checks the delivery itself and does not trust the worker's logs. See "Strict judge" below.
4. `job_verdict` records the judge's decision. To pass, every check must have passed and every open item must be answered. A fail records a reason, which `job_status` shows to the worker for the next round.
5. `job_pay` writes a payment to the ledger. It only does so for a job whose latest delivery has a passing verdict tied to that delivery's sha256.

## Questions and spec versions

`job_question` records a question (`q1`, `q2`, ...) on a job that is neither closed nor paid. `job_answer` records the answer; with `spec` and `commit` together it pins a new spec version after the same checks `job_post` makes, and clears the job's mutant cache. Each version keeps `rel`, `path`, `commit`, `sha256`, `commit_sha256` and the time it was pinned; a job written before versions has one, made from its `spec` and `commit`. Each delivery records the version that was current when it was made, and `job_judge` judges it against that version's commit and text. `job_verdict` refuses a pass while any question is open.

## Lint

`job_lint(spec, repo, commit)` reads the spec on disk and the repository at the commit, changes nothing and returns a list of warnings, each with `code`, `line`, `text` and `hint`: `uncommitted` (the disk text is not the committed one; the other checks run on the disk text), `invalid` (a refusal `job_post` would make, from the same validation function), `vague` (a requirement or edge case with an unmeasurable word and no digit), `ref` (a reference to an undefined item), `untested` (a test file naming a scope file's stem that no gate command runs; test files are Python `test_*.py` under `tests/`, Rust `**/tests/*.rs` and JavaScript `*.test.js`, `*.spec.js` or `.js` under `test/` or `tests/`, run by `node --test` or `npm test`), `pinned` (a code name from an inline code span, not one of the `lightjob-context` symbols, that occurs outside string literals and comments in a test function the gate runs which asserts equality with a literal) and `enumeration` (a code name that occurs nowhere outside the spec and `docs/`, while a test file has one line or one `[...]` list holding at least 3 distinct names of the repository with its prefix up to its first `_`). `pinned` and `enumeration` list up to 5 files, one warning for the files outside the scope (hint: add it to the scope) and one for those inside (hint: allow that test to change in the requirements), and skip a test file whose path the requirements or edge cases already name. `job_post`, and `job_answer` when it pins a version, return the same list as `warnings` and do not store it.

## Evidence

A spec may hold a fenced block `lightjob-evidence`, one item a line: `<path>: <what it must show>`, split at the first `": "`. The path is relative to the delivery's `evidence/` directory and uses `/`. `job_post` refuses a block with no item, and a line whose path leaves `evidence/` (a `..` part with `/` or `\`, or an absolute path such as `/x`, `\x`, `C:\x`, `C:x` or `\\host\x`) or is listed twice. `job_brief` shows the listed files and that they go in `evidence/` of the delivery.

When the delivery's spec version has the block, `job_judge` adds a check `evidence`, whether or not the patches apply. It reads each listed file from the delivery's tar (exact case) and fails when one is missing, empty or over 20 MiB, naming it. Every listed file present becomes an open item of kind `evidence` with `file`, `text` (the line's description), the file's `sha256` and its absolute `path` in the job store. The MCP answer of `job_judge` lists them under `evidence` and returns each png, jpg or gif among them as image content. `job_verdict` refuses a pass when the `evidence` check failed, and refuses an accepting answer to an `evidence` item whose `why` is shorter than 20 characters or repeats the line's description.

## Merge

`job_merge(job)` brings a passed delivery into the repository, and proves first that the whole suite still passes on the repository as it is now. It is refused for a closed job, unless the latest delivery has a passing verdict tied to its sha256 and its tar still hashes to it; a paid job may be merged, a job merged once is refused with the merged `HEAD`. It also refuses, changing nothing, while a `rebase-apply`, `rebase-merge`, `MERGE_HEAD` or `CHERRY_PICK_HEAD` exists, while the index differs from `HEAD`, and while the working tree has changes (untracked files included) in a path the patches touch or create, compared case-insensitively when `core.ignorecase` is true.

It clones the repository at its current `HEAD` into a fresh directory under the job store, applies only the delivery's `patches/` with `git am -3`, and runs the merge commands there, with the `sibling` lines, `timeout` and `lightjob-env` of the delivery's spec version (whose text is checked against its `commit_sha256`). The merge commands are those of an optional fenced block `lightjob-merge`, one command a line, else the gate's commands; `job_post` refuses an empty block and `job_brief` shows them as `gate.merge`. Only when the patches apply, every command exits 0, `HEAD` has not moved and the refusals above still do not hold does it apply the same patches to the repository with `git am -3` and the repository's own git identity; when the tree of the new `HEAD` differs from the tested one, the apply is undone. On any failure the repository keeps its branch, `HEAD` and `git status --porcelain` output, with no `rebase-apply` left. Every attempt is recorded on the job, and `job_status` lists them under `merges`: `merged`, the new `head`, the `base` it was tested on, each command's exit code, time, log and log sha256, `untested_local_changes` (changed paths the patches do not touch), and `failed`, naming what failed. The clone is removed afterwards, read-only files included; a removal that fails is reported as `cleanup`.

## Strict judge (`job_judge`)

The spec file must hold two fenced blocks. `lightjob-scope` lists the paths a delivery may change, one glob per line. `lightjob-gate` lists the commands to run, one per line, all of which must exit 0. `job_judge`:

- clones the repository (`git clone --shared`) into a fresh directory under the job store, checks out the pinned commit, and applies the delivery's patches with `git am`. If any patch fails to apply, the check fails.
- **scope:** lists every path the patches change, and fails on any path that matches no scope glob.
- **gate:** runs each gate command in the clone with a time limit (default 1800 s each, set by a `timeout:` line in the gate block). It keeps the full output in a log file with its sha256, and records each exit code and wall time. Any non-zero exit fails the check.
- **shortcut scan:** looks at the added lines of the diff for `TODO`, `FIXME`, `XXX`, `todo!(`, `unimplemented!(`, `#[ignore`, `@pytest.mark.skip`, `allow(` and `noqa`, and for skip, disable or bypass wording near test code. Each hit becomes an open item with the file, line and text.
- **deviations:** every line under a heading `Deviations` in the delivery's `notes.md` becomes an open item.
- returns the report: the checks with their results, the log paths and hashes, and the open items with their ids.

`job_verdict(job, pass, reason, answers)` takes `answers`: one entry per open item id, each with `accept` true or false and a non-empty `why`. It refuses a pass that is missing any of these:

- a judge report for the latest delivery;
- passed apply, scope and gate checks, and a passed evidence check when the spec has the block;
- an answer for every open item, with every one accepted.

A fail needs a non-empty reason. A verdict always names the delivery sha256 it judges.

## Tools

`job_post(spec, repo, commit, bounty, title)`, `job_deliver(job, dir | clone, notes)`, `job_judge(job)`, `job_verdict(job, pass, reason, answers)`, `job_pay(job)`, `job_status(job?)`, `job_question(job, text)`, `job_answer(job, question, text, spec?, commit?)`, `job_lint(spec, repo, commit)`, `job_merge(job)`, `job_inspect(job, item? | diff?, file?)`. `job_inspect` with `item` gives an open item of the latest report whole, with the notes.md deviation line as delivered; with `diff` it gives the latest delivery's patches as `git format-patch` wrote them, the lines added and removed per file, cut at 64 KiB with `truncated` and the full `bytes`. `job_status` with no job lists all jobs with their state, rounds and bounty. With a job, it gives the full history: deliveries, reports, verdicts and payment. Nothing else is in scope: no networking, no chain, no accounts.

Errors come back as MCP tool results with `isError` true and a message saying what is wrong and what would fix it.

## State

All state lives under a directory given by `--dir`, else by the environment variable `LIGHTJOB_DIR` when it is set and not empty, else `.lightjob` in the user's home directory; the server writes the absolute directory and its source to stderr at start: `jobs/<id>/job.json`, `jobs/<id>/deliveries/<n>/` (the copy, the tar and its sha256), `jobs/<id>/reports/<n>.json`, logs, and `ledger.json`. `job_pay` and `job_close` remove `jobs/<id>/warm` once their result is recorded and report `freed_bytes`; a removal that fails is reported as `cleanup` and does not undo the payment or closing. Writes are atomic: write a temporary file, then rename it.

## Tests

`tests/` uses `unittest` and builds a throwaway git repository in a temporary directory, with a spec holding scope and gate blocks (the gate runs `python -c` commands). It covers, at least:

- a clean delivery that passes all the way to payment;
- a patch outside scope, which fails;
- a failing gate command, which fails;
- a patch that does not apply;
- a `TODO` and a `#[ignore` in added lines, which become open items;
- a pass refused while an item is unanswered or rejected;
- `job_pay` refused before a pass, and refused for an older delivery's pass after a new delivery;
- a spec changed after posting, which `job_judge` refuses with a sha256 mismatch;
- the MCP protocol itself, over stdio: `initialize`, `tools/list`, one `tools/call`.

## Scope

`lightjob/` (the package), `tests/`, `README.md` (how to run it and register it as an MCP server), `pyproject.toml`.

```lightjob-scope
lightjob/**
tests/**
README.md
pyproject.toml
```

## Gate

```lightjob-gate
python -m compileall -q lightjob tests
python -m unittest discover -s tests -v
```

## Rules for this job

- Standard library only. English only. No quick fixes: no skipped tests, no special cases for tests, no TODOs. What cannot be done properly goes under "Deviations" in `notes.md`.
- Deliver into a directory: `patches/` (`git format-patch <base>..HEAD`), `notes.md` (what was built, the gate's commands and exit codes, deviations) and `gate.log`. Announce its path and the sha256 of a tar of it.
