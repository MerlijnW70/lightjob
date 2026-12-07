# Resume from the command line, and a clear hint at safe moments
Why: right after a Claude Code `/clear`, a `SessionStart` hook can put text into the new context, but only through a command's stdout, and a hook that is slow, noisy or failing does harm. `python -m lightjob --resume` prints the unfinished work in a few short lines and never fails; and the tools whose answer marks a safe moment to clear say so.

## Requirements
R1: `python -m lightjob [--dir <state>] --resume [--repo <path>]` builds a `Lightjob` on the state directory chosen as today, calls `resume(repo=<path or None>)`, prints the text of R2 to stdout and exits 0. It speaks no MCP, starts no process, writes nothing to stderr (the state directory line of `main` is not written in this mode) and writes no file. `--repo` without `--resume` is refused by the argument parser.
R2: The text is empty when there are no listed jobs and no drafts. Otherwise its first line is `lightjob: <j> unfinished jobs, <d> drafts (state <state root>). Resume one with job_resume <id>.`, followed by one line per listed job, `job <id> [<state>] <title cut to 60> -> <next.tool or "nothing"> (<next.who or "-">): <next.why cut to 100>`, with ` CLONE MISSING` appended when the entry has `"clone_missing": true`, then one line per draft, `draft <rel> in <repo> (linted <linted>, <warnings> warnings, not posted)`, with ` MISSING` appended when the draft has `"missing": true`. Cuts follow `jobs.cut`. At most 15 job and draft lines are printed in that order; when more exist the last line is `... and <k> more: call job_resume`.
R3: Any exception while building the text (an unreadable state directory, a broken `job.json`, anything else) makes `--resume` print nothing and exit 0. The command finishes within 3 s on a state directory of 100 jobs, measured in the test.
R4: In `server.tool_result`, a successful answer of `job_post`, `job_close`, `job_pay` and `job_merge` with `"merged": true` gets a second content item `{"type": "text", "text": "Safe to clear: this job's state is saved. After /clear, resume with job_resume <id>."}` with the job's id; every other answer, every refusal, and the first content item of these four are unchanged. `job_pay` of a job with `merge_due` true instead says `"Safe to clear after job_merge <id>; resume with job_resume <id>."`.
R5: The README gains a section `Resuming after a clear` (before `Running the tests`, and the section list `SECTIONS` in `tests/test_readme.py` updated to match) of at most 12 lines: what `job_resume` and `job_note` keep, the `--resume` command, and a Claude Code `SessionStart` hook with matcher `clear` that runs it. The README stays within its line limit.
R6: Tests in `tests/test_resume_cli.py`: the R2 text for no jobs (empty), for jobs and drafts, for cuts, `CLONE MISSING` and `MISSING`, and for 20 jobs (15 lines plus the `more` line); R1 through `server.main` with captured stdout and stderr (empty stderr) and through a real `python -m lightjob --resume` subprocess on a temporary state directory; R3 with a `job.json` that is not JSON and with a state path that is a file, both printing nothing with exit 0, and the 3 s bound on 100 jobs; R4 for each of the four tools, for a merge that failed (no second item), for a refusal, and for pay with a merge due.

## Edge cases
E1: A state directory that does not exist prints nothing and exits 0, and is not created.

```lightjob-context
lightjob/server.py#main
lightjob/server.py#state_dir
lightjob/server.py#tool_result
lightjob/jobs.py#resume
lightjob/jobs.py#cut
```

```lightjob-scope
lightjob/**
tests/test_resume_cli.py
tests/test_server.py
tests/test_readme.py
tests/test_state_dir.py
README.md
```

```lightjob-gate
timeout: 900
warm: true
fast: python -m unittest tests.test_resume_cli tests.test_server tests.test_readme -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
