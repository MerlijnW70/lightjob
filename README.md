# lightjob

A minimal MCP server for small build jobs with a strict judge. Python 3.11+ standard library only; one stdio
MCP server; state in plain JSON files. The full specification is `docs/spec.md`.

## Run it

```
python -m lightjob --dir ./.lightjob
```

The server speaks newline-delimited JSON-RPC 2.0 on stdin and stdout. `--dir` is the state directory
(default `./.lightjob`). `git` must be on `PATH`. After `pip install .` the same server is the `lightjob` command.

## Register it as an MCP server

Claude Code:

```
claude mcp add lightjob -- python -m lightjob --dir /path/to/state
```

Any client that takes a JSON configuration (run it from the repository, or install the package first):

```json
{
  "mcpServers": {
    "lightjob": {
      "command": "python",
      "args": ["-m", "lightjob", "--dir", "/path/to/state"]
    }
  }
}
```

## Tools

- `job_post(spec, repo, commit, bounty, title)`: `spec` is the spec file, absolute or relative to `repo`. It must
  be tracked in `commit` and equal to that version on disk. The job keeps the sha256 of the file on disk and of
  its committed version, the resolved commit sha, the repository path and the bounty.
- `job_deliver(job, dir)`: `dir` holds `patches/*.patch` (from `git format-patch <base>..HEAD`), `notes.md` and
  logs. It is copied into the store, packed into `delivery.tar`, and the tar's sha256 is recorded.
- `job_judge(job)`: judges the latest delivery once. It refuses when the spec file's sha256 no longer matches the
  posted one, or when the delivery's tar no longer matches its sha256. It clones the repository with
  `git clone --shared` into a fresh directory, checks out the commit, applies the patches with `git am`, and runs
  the scope check, the gate (each command through the shell, with the time limit from a `timeout:` line, default
  1800 s), the shortcut scan of added lines and the `Deviations` section of `notes.md`. Each finding of the last
  two is an open item with an id.
- `job_verdict(job, pass, reason, answers)`: `answers` is a list of `{"id", "accept", "why"}`. A pass needs a
  report for the latest delivery, passed apply, scope and gate checks, and every open item answered and accepted.
  A fail needs a reason. One verdict per delivery; it names the delivery sha256.
- `job_pay(job)`: writes the bounty to `ledger.json` when the latest delivery has a passing verdict for its sha256.
- `job_status(job?)`: all jobs with state, rounds and bounty, or one job's full history.

The shortcut scan flags added lines holding `TODO`, `FIXME`, `XXX`, `todo!(`, `unimplemented!(`, `#[ignore`,
`@pytest.mark.skip`, `allow(` or `noqa`, and words starting with skip, disabl or bypass on added lines that are
in a file whose path has a component containing `test`, or that mention `test` themselves.

## State

```
<dir>/ledger.json
<dir>/jobs/<id>/job.json
<dir>/jobs/<id>/deliveries/<n>/files/          the copy of the delivery
<dir>/jobs/<id>/deliveries/<n>/delivery.tar
<dir>/jobs/<id>/deliveries/<n>/delivery.sha256
<dir>/jobs/<id>/reports/<n>.json
<dir>/jobs/<id>/logs/<n>/gate-<k>.log
<dir>/jobs/<id>/work/<n>-*/clone               the judge's clone
```

JSON files are written to a temporary file and renamed into place.

## Tests

```
python -m compileall -q lightjob tests
python -m unittest discover -s tests -v
```
