# Drafts and paused jobs: nothing unposted or stopped-for-now falls out of job_resume
Why: a spec that was linted but not yet posted is unknown to lightjob, so a `/clear` before `job_post` loses track of it. And `job_close` is the only way to stop a job: jobs 49 and 50 were closed with "Stopped by the user to focus on lightjob improvements", so `job_resume` treats them as finished and nothing can carry them on.

## Requirements
R1: `Lightjob.lint` records a draft after it has linted: the file `drafts/<key>.json` under the state root, where `<key>` is the sha256 hex of `<resolved repo path, os.path.normcase'd>\n<spec rel>`, written with `store.write_atomic` and holding `{"repo", "rel", "commit", "linted", "warnings"}`: `repo` the resolved repo path, `commit` the resolved sha (the `sha` in `Lightjob.lint`), `linted` the time `self.clock()` gives in ISO form with microseconds, `warnings` the number of warnings. A later lint of the same repo and spec replaces it. The answer of `lint` and of `job_lint` is unchanged.
R2: `Lightjob.post` removes the draft of the posted repo and spec with `os.remove`, after the job is saved. `FileNotFoundError` means no draft and is no error. Any other `OSError` does not fail the post; the post's answer gains `"draft_left": "<path>"` in that case only.
R3: `job_resume` without `job` gains the key `drafts`: every draft, ordered by ascending `linted`, ties broken by `repo` then `rel`, each `{"repo", "rel", "commit", "linted", "warnings"}`; with `repo`, only drafts of that repository, matched as jobs are. A draft file that is not valid JSON is skipped. A draft whose spec file no longer exists in its repo working tree is listed with `"missing": true`. Assertions in `tests/test_resume.py` that compare the whole listing answer (such as `{"jobs": []}`) are updated to include `drafts`; no other assertion there changes.
R4: `job_close` gains an optional boolean argument `paused` (default false; any non-bool is refused). With true, the stored close record gains `"paused": true`. The job's state stays `closed` everywhere (`Lightjob.state`, `job_status`), so every existing refusal of a closed job still applies.
R5: A new tool `job_reopen` with the required argument `job`, served by `Lightjob.reopen(job_id)`. It refuses a job that is not closed, and a closed job whose close record has no `"paused": true`, naming why. Otherwise it moves the close record into a list `job["reopened"]` (each entry the old record plus `"reopened": <now()>`), removes `job["closed"]`, saves the job and answers `Lightjob.summary(job)`. The job is then in the state it had before it was closed.
R6: `job_resume` lists a paused job (closed with `"paused": true`) as unfinished, with `next` = `{"tool": "job_reopen", "who": "poster", "why": "paused: <close reason cut to 300 characters>"}`; a closed job without it stays finished, as today. `job_resume` with `job` of a paused job gives the same `next`.
R7: The README's tool table gains a `job_reopen` row, its `job_close` row mentions `paused` and its `job_resume` row mentions drafts; the `job_resume` tool description mentions drafts and paused jobs; the tool schema of `job_close` lists `paused`; the unknown-tool error says `seventeen job_ tools`, with its test in `tests/test_server.py` renamed to `test_unknown_tool_names_seventeen_tools`, and the tool name list in `tests/test_lightjob.py` updated.
R8: Tests in `tests/test_drafts_pause.py`: R1 file name and content, a second lint replacing the first, lint's answer equal with and without an existing draft; R2 removal on post, post without a draft, and the `draft_left` answer when removal fails (patch `os.remove` to raise `PermissionError` for the draft's path only, passing every other path through); R3 ordering, the `repo` filter, the invalid JSON skip and `missing`; R4 refusal of `paused` as `"yes"` and `1`, and state `closed` with `paused`; R5 refusal of an open job, a paid job and a closed job without `paused`, then a paused job that is reopened from state `open`, and one from state `failed` that takes a new delivery after reopening; R6 for the listing and for one job.

## Edge cases
E1: A job closed, reopened and closed again as paused is listed by R6; its `reopened` list keeps the first close.
E2: The draft key for the same repository given in another spelling (a trailing separator, or a `..` segment) is the same file; on Windows (`skipUnless(os.name == "nt")`) also with other letter case and `/` for `\`.

```lightjob-context
lightjob/jobs.py#lint
lightjob/jobs.py#post
lightjob/jobs.py#close
lightjob/jobs.py#resume
lightjob/jobs.py#next_action
lightjob/store.py#write_atomic
lightjob/server.py#call_tool
```

```lightjob-scope
lightjob/**
tests/test_drafts_pause.py
tests/test_resume.py
tests/test_server.py
tests/test_lightjob.py
tests/test_readme.py
README.md
```

```lightjob-gate
timeout: 900
warm: true
fast: python -m unittest tests.test_drafts_pause tests.test_resume -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
