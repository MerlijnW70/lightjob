# Make the test suite pass on machines other than the one it was written on

Why: on GitHub the suite fails on Linux, macOS and Windows, so it cannot warn about a real problem there. No failure points to a fault in `lightjob`. The machines have no git name, their temporary folder has a second name (`/var` is a link to `/private/var` on macOS, `RUNNER~1` is short for `runneradmin` on Windows), and they are slower.

## Requirements

R1: Loading `tests/test_lightjob.py` points `GIT_CONFIG_GLOBAL`, for this process and every program it starts, to a file of its own. That file sets `user.useConfigOnly` to true, holds no name and no email, and keeps the value that `core.autocrlf` had in the user's own file, if it had one. `GIT_ENV` holds the same setting.
R2: Every repository in which a test expects `job_merge` to commit gets a name and an email in its own git configuration, set by the test code. `test_a_missing_identity_leaves_the_repository` keeps checking a repository without them.
R3: Loading `tests/test_lightjob.py` sets `tempfile.tempdir` to the real path of the temporary folder, before the module makes its first folder. Every module in `tests` that uses `tempfile` loads `test_lightjob`, directly or through another test module, so this also holds when one module runs alone.
R4: These tests stop depending on the speed or the clock of the machine, and still fail when the code they check breaks. `test_a_replace_that_fails_twice_then_succeeds_writes_the_file` checks the pauses given to `sleep`. `test_each_run_gets_the_gate_timeout` checks the limits given to the runs. `test_a_status_file_read_mid_write_is_retried` completes the file from the pause of `read_status`, without a timer. `test_a_long_gate_gives_judging_then_the_report_through_a_new_server` has no lower limit above 0 for `seconds`.
R5: `test_five_thousand_files_lint_within_five_seconds` gets a name without a time, checks that the lint starts at most 10 programs for the 5000 files, and has a time limit of 120 seconds.
R6: `CoverageOverBudgetTests` and `MutantsOverBudgetTests` use a budget of 6 seconds and a slow function of 9 seconds, and their other time limits follow from those two numbers. The verdicts they expect do not change.
R7: `test_catches_chmod_permission_error` passes on every Python version from 3.11, also where `shutil.rmtree` adds the path to the error. It still checks that the answer starts with `cannot remove`, names the folder and holds `denied chmod`.
R8: Add `tests/test_suite_environment.py` with a test for each of E1 to E4.
R9: Only files in `tests` change. No test is removed or skipped, and no assertion is removed or weakened other than as R4 to R7 say.

## Edge cases

E1: A child process whose temporary folder is reached through a link, a junction on Windows and a symbolic link elsewhere, and which has no git name, runs `test_server.JudgeAnswerTests.test_passing_judge_answer`, `test_compact_resume_prune`, `test_state_dir`, `test_mutants.MutantUnitTests.test_monitoring_and_settrace_give_the_same_coverage` and `test_drafts_pause.PostTests.test_a_draft_that_cannot_be_removed_is_named` without a failure.
E2: In a child process that loads `test_lightjob` while the user's git file holds a name, an email and `core.autocrlf`, git finds no name and no email, finds the same `core.autocrlf`, and a commit in a repository without a name of its own fails.
E3: The user's own git file has the same bytes after such a child process.
E4: A module in `tests` that uses `tempfile` without loading `test_lightjob` is reported by name.

```lightjob-context
tests/test_lightjob.py#JobCase
tests/test_lightjob.py#build_template
tests/test_fast_prune.py#Own
lightjob/jobs.py#read_status
lightjob/judge.py#repeat_check
```

```lightjob-scope
tests/*.py
```

```lightjob-gate
timeout: 900
warm: true
mutants: off
max-diff: 400
fast: python -m unittest discover -s tests -p test_suite_environment.py -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
