# lightjob

lightjob is a minimal MCP server that turns a written spec into a job. A coding agent does the job in a clone of a git repository. A gate and a judge check the delivery before it is paid and merged.

## The loop

1. `job_post` pins a spec file at a commit with a bounty.
2. `job_brief` shows the worker the requirements, scope, gate and rules.
3. `job_gate` runs the gate in the worker's clone.
4. `job_deliver` hands in patches, notes and logs as a round, straight from the worker's clone or from a directory.
5. `job_judge` applies the latest delivery, checks scope, gate, shortcuts and comments, and reads the deviations.
6. `job_verdict` records a pass or fail.
7. `job_pay` writes the payment to the ledger once the delivery has passed.
8. `job_merge` applies the passed patches to the repository after the merge commands pass.

`.agents/skills/lightjob-spec-loop/SKILL.md` bundles a reusable 5-step agent skill for this loop (repo scan, ambiguity questions, standing gate defaults, `job_lint` to `[]`, separated worker and independent judge); copy it to your agent's global skills folder (e.g. `~/.gemini/config/skills/lightjob-spec-loop/`) to use it across repositories.

## Installing and connecting

lightjob needs Python 3.11 or newer and uses only the standard library.

```
pip install -e .
python -m lightjob
```

The server speaks MCP on stdin and stdout. It keeps its state in one directory, chosen in this order: the `--dir` argument, then the `LIGHTJOB_DIR` environment variable when it is not empty, then `~/.lightjob`. It prints the choice on stderr at start.

Claude Code:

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

Gemini CLI:

```json
{
  "mcpServers": {
    "lightjob": {
      "command": "lightjob",
      "args": ["--dir", "/path/to/state"]
    }
  }
}
```

Antigravity:

```json
{
  "mcpServers": {
    "lightjob": {
      "command": "python",
      "args": ["-m", "lightjob"],
      "env": {"LIGHTJOB_DIR": "/path/to/state"}
    }
  }
}
```

## Tools

| Tool | What it does |
| --- | --- |
| `job_post` | Post a job: pin a spec file in a git repository at a commit, with a bounty. |
| `job_lint` | Warn about a spec before posting it; changes nothing. |
| `job_brief` | Show the exact work and rules of a job. |
| `job_gate` | Run the job's gate in your clone: the fast gate if the spec has fast lines, else the full gate. With `full` true it also warns about the lines the judge will flag, and marks a run with uncommitted changes `dirty`; such a run backs no delivery. |
| `job_inspect` | Read one open item of the latest report whole, or the latest delivery's diff with lines added and removed per file. |
| `job_deliver` | Deliver a round: from a clone with `notes` (lightjob writes patches, notes and the last full gate's logs), or a directory with patches, notes and logs. Refused once the job is merged, and for a clone with a merge commit after the base commit. |
| `job_judge` | Judge the latest delivery in the background, waiting up to `wait` seconds (default 90) for the report; past that it answers state `judging`. |
| `job_verdict` | Record a pass or fail for the latest delivery; with `delivery`, only when that is the latest one. Without it, refused while the latest delivery has no report and an earlier one has a report but no verdict. |
| `job_pay` | Write a payment to the ledger for a job whose latest delivery passed. |
| `job_merge` | Apply a passed delivery's patches to the repository if the merge commands pass in a clone. |
| `job_question` | Ask the poster a question about a job. |
| `job_answer` | Answer a question; with spec and commit, pin a new spec version. |
| `job_close` | Close a job that is not paid, or a paid job whose merge is due and will not be done, with a reason; with `paused` true, only for a job that is not paid, `job_reopen` can take it up again. |
| `job_reopen` | Reopen a job that was closed with `paused` true. |
| `job_note` | Keep a note beside a job of any state; notes are context only, `job_resume` lists the newest five. |
| `job_resume` | The next action from stored state: with `job`, its open questions and items and who calls which tool next; without, every unfinished job (paused ones too) and every draft linted but not posted, optionally of one `repo`. With `job` it also reports the worker's clone from the last gate or delivery: whether it exists, is dirty, holds undelivered commits or sits in a temporary folder. Without `job`, jobs whose file cannot be read are under `broken`. |
| `job_status` | List all jobs, those whose file cannot be read under `broken`, or give the full history of one. |
| `job_prune` | Remove finished judge work directories and, with `clones` true, clean merged worker clones of paid jobs; `dry_run` reports without deleting. `kept` names the clones that stay because they can hold other work, `broken` the jobs whose file cannot be read; while a job is broken no clone is removed. |

## Spec format

A spec is a markdown file. Its first line is a `# ` title. A line `Why: ...` gives the reason. A `## Requirements` section holds items written `R1: ...`, `R2: ...`. An optional `## Edge cases` section holds items written `E1: ...`. Fenced blocks named `lightjob-...` carry the machine-read parts:

| Block | Content |
| --- | --- |
| `lightjob-scope` | Required. One path glob per line; the delivery may change only these. |
| `lightjob-gate` | Required. One command per line, and the gate options below. |
| `lightjob-context` | References such as `path:10-20` or `path#symbol`, shown in the brief. |
| `lightjob-examples` | One example per line, written `<call> => <expect>`. |
| `lightjob-evidence` | One item per line, written `<path>: <what it must show>`; paths stay inside `evidence/`. |
| `lightjob-merge` | Commands `job_merge` runs; without the block it runs the gate's commands. |
| `lightjob-env` | One `NAME=value` per line, set when the gate runs. |

## Gate options

A line of the `lightjob-gate` block that does not start with one of these options is a command.

| Option | Meaning |
| --- | --- |
| `timeout` | Seconds allowed per command, a positive number. |
| `warm` | `true` or `false`: reuse one clone between judgings. |
| `keep` | A path glob that a warm clone keeps when it is reset; may repeat. |
| `sibling` | `name=path@commit`: a second repository checked out at a commit next to the clone; may repeat. |
| `comments` | `allowed`: lets the delivery add comments and docstrings. |
| `mutants` | Number of mutants from 1 to 100, `off`, or `cargo` to run cargo-mutants on the changed Rust code. |
| `mutants-budget` | Seconds for running mutants, from 1 to 600, default 60; the coverage run before them has the gate `timeout`, and `job_judge` counts mutants left over under `not_run`. A mutant whose tests run out of time runs once more alone, within the budget, and counts under `not_run` when the budget does not allow that. With `mutants: cargo` from 1 to 3600, default 600, without second runs. |
| `mutants-args` | Words passed to cargo-mutants after `--`, for example `--release`. |
| `fast` | A command `job_gate` runs instead of the full gate; may repeat. |
| `repeat` | Run the last command this many times, from 2 to 50. |
| `load` | Busy processes, from 0 to 256 or `auto`, kept running while the repeats run. |
| `max-rounds` | Maximum delivery rounds from 1 to 20 before escalating to the poster. |
| `max-diff` | Maximum total added and removed lines in a delivery diff, from 1 to 100000. |

## Resuming after a clear

`job_resume` lists the unfinished jobs and drafts, or one job's next step; `job_note` keeps what you learned. Both survive a `/clear`, because they live in the state directory. `python -m lightjob --resume` prints the same list as text without speaking MCP (`--repo <path>` limits it to one repository), and nothing while a job file cannot be read. A Claude Code `SessionStart` hook with matcher `clear` can run it:

```
{"hooks": {"SessionStart": [{"matcher": "clear", "hooks": [{"type": "command", "command": "python -m lightjob --resume"}]}]}}
```

## Running the tests

```
python -m unittest discover -s tests -q
```

`tests/test_readme.py` checks that the tables and config examples above match the code.

lightjob is released under the MIT license; see `LICENSE`.
