# Resume from the command line, and a clear hint at safe moments
Why: right after a Claude Code `/clear`, a `SessionStart` hook can put text into the new context, but only through a command's stdout, and a hook that is slow, noisy or failing does harm. `python -m lightjob --resume` prints the unfinished work in a few short lines and never fails; and the tools whose answer marks a safe moment to clear say so.

## Requirements
R1: `python -m lightjob [--dir <state>] --resume [--repo <path>]` builds a `Lightjob` on the state directory chosen as today, calls `resume(repo=<path or None>)`, prints the text of R2 to stdout and exits 0. It speaks no MCP, starts no process, writes nothing to stderr (the state directory line of `main` is not written in this mode) and writes no file. `--repo` without `--resume` is refused by the argument parser, and `--resume` with `--judge-one` too. The mode is handled before `main` writes its stderr line. The text is built by a new function `server.resume_text(app, repo)` and written with `sys.stdout.write`, after encoding it to the stdout encoding with `errors="replace"` and decoding it back, so a non-ASCII title on a cp1252 console cannot fail the write.
R2: The text is empty when there are no listed jobs and no drafts. Otherwise its first line is `lightjob: <j> unfinished jobs, <d> drafts (state <state root>). Resume one with job_resume <id>.` (`<j>` and `<d>` count every listed job and draft, not only the printed ones), followed by one line per listed job, `job <id> [<state>] <title cut to 60> -> <next.tool, or nothing when it is null> (<next.who, or - when it is null>): <next.why cut to 100>`, with ` CLONE MISSING` appended when the entry has `"clone_missing": true`, then one line per draft, `draft <rel> in <repo> (linted <linted>, <warnings> warnings, not posted)`, with ` MISSING` appended when the draft has `"missing": true`. Cuts follow `jobs.cut`. At most 15 job and draft lines are printed in that order; when more exist the last line is `... and <k> more: call job_resume`.
R3: Any exception while building or writing the text (an unreadable state directory, a broken `job.json`, anything else) makes `--resume` print nothing and exit 0; one broken job empties the whole text, no job is skipped. `resume_text` on a state directory of 100 jobs finishes within 10 s, timed in-process in the test; the subprocess run of R6 is not timed.
R4: In `server.tool_result`, a successful answer of `job_post`, `job_close` and `job_pay`, and of `job_merge` when its answer has `"merged": true` (the other three have no such condition), gets a second content item `{"type": "text", "text": "Safe to clear: this job's state is saved. After /clear, resume with job_resume <id>."}` with the job's id, taken as `value.get("job", value.get("id"))`; every other answer, every refusal, and the answer dicts and first content items of these four are unchanged. `job_pay` of a job whose stored `job.json` has `merge_due` true after the call (read with `app.store.load_job`) instead says `"Safe to clear after job_merge <id>; resume with job_resume <id>."`.
R5: The README gains a section `Resuming after a clear` (before `Running the tests`, and the section list `SECTIONS` in `tests/test_readme.py` updated to match) of at most 12 lines: what `job_resume` and `job_note` keep, the `--resume` command, and a Claude Code `SessionStart` hook with matcher `clear` that runs it. The README stays within its line limit.
R6: Tests in `tests/test_resume_cli.py`: the R2 text for no jobs (empty), for jobs and drafts, for cuts, `CLONE MISSING` and `MISSING`, and for 20 jobs (15 lines plus the `more` line); R1 through `server.main` with captured stdout and stderr (empty stderr) and through a real `python -m lightjob --resume` subprocess on a temporary state directory; R3 with a `job.json` that is not JSON and with a state path that is a file, both printing nothing with exit 0, and the 10 s bound of `resume_text` on 100 jobs; R4 for each of the four tools, for a merge that failed (no second item), for a refusal, and for pay with a merge due.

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
