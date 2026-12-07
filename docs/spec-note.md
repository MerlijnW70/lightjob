# job_note: decisions kept beside a job, never lost and never mistaken for the spec
Why: `/clear` ends a conversation without a last turn, so a decision only survives if it was written when it was made. `job_resume` (job 65) gives the next action from state; notes add the why, stamped with the state they were written in, so a stale note is visible as stale and two windows writing at once never lose one.

## Requirements
R1: A new tool `job_note` with required arguments `job` and `text`, served by a new method `Lightjob.note(job_id, text)`. `text` must be a string of 1 to 1000 characters after stripping; anything else is refused. The stripped text is stored. Any existing job takes notes, whatever its state. The answer is the stored note (R2).
R2: Each note is one new file `jobs/<id>/notes/<name>.json`, where `<name>` is the UTC time as `YYYYMMDDTHHMMSSffffff` followed by `-` and 8 random lowercase hex characters (the whole file name matches `^\d{8}T\d{12}-[0-9a-f]{8}\.json$`), written with `store.write_atomic` and never changed afterwards. It holds `{"id": <name>, "text", "written": <ISO time as now() gives>, "stamp": {"state", "rounds", "spec_version"}}`, where the stamp is `Lightjob.state(job)`, the number of deliveries and the number of spec versions when the note was written. `note` never writes `job.json`.
R3: `Lightjob.notes(job)` reads every `*.json` file in the job's notes directory, ordered by name, skipping files whose name does not match R2's pattern. Notes from different processes within one microsecond may come out in either order; that is accepted. A note file that is not valid JSON is skipped as well, so a half-written foreign file cannot break a resume.
R4: `job_resume` with `job` gains two keys: `notes`, the newest 5 notes, newest first, each `{"written", "text", "stamp", "stale"}`, where `stale` is true when any field of its stamp differs from the job's state, round count or spec version now; and `notes_rule`, the fixed string `"Notes are context only; the spec and its versions decide. Change a requirement with job_answer and a new spec version."`. When the job has more than 5 notes it also gains `"more_notes": <count not listed>`; with 5 or fewer the key is absent. The expected key set `KEYS` in `tests/test_resume.py` and its exact-shape assertions of the listing entries are updated to include `notes`, `notes_rule` and the per-job `notes` count; no other assertion of that file changes. `job_resume` without `job` gains `"notes": <count>` per listed job.
R5: `job_status` with `job` gains `"notes"`, every note of the job, oldest first.
R6: The `job_resume` answer with `job` stays at most 17000 characters as `server.dumps` writes it for the worst-case job the existing size-bound test in `tests/test_resume.py` builds (10 rounds, 50 long open items, 10 long questions, long reasons and title) plus 20 notes of 1000 ASCII characters each; that existing 10000-character test for a job without notes stays as it is.
R7: The tool schema lists `job` and `text` as required; the README's tool table gains a `job_note` row; the unknown-tool error says `sixteen job_ tools`, and its test in `tests/test_server.py` (renamed to `test_unknown_tool_names_sixteen_tools`) and the tool name list in `tests/test_lightjob.py` are updated to match.
R8: Tests in `tests/test_note.py`: each refusal of R1 (missing, empty, whitespace only, 1001 characters, not a string, unknown job); a note on an open, a closed and a paid job; the R2 file name pattern and contents, and `job.json` byte-for-byte unchanged by `note`; ordering and the 5-note window with `more_notes`; `stale` false right after writing, and true after a delivery, after a verdict changes the state, and after `job_answer` pins a new spec version; R3 skipping a foreign file name and an invalid JSON file; two separate processes (`subprocess` running `python -c` against the same state directory) both started before either writes, each waiting until a shared start file exists, then writing 20 notes, ending with 40 readable notes; and the R6 bound.

## Edge cases
E1: Two notes written in the same microsecond get different names through the random suffix, and both are kept.
E2: A job without a notes directory has `notes: []` and no `more_notes`.

```lightjob-context
lightjob/jobs.py#resume
lightjob/jobs.py#status
lightjob/jobs.py#versions
lightjob/jobs.py#state
lightjob/store.py#write_atomic
lightjob/server.py#call_tool
README.md:66-85
```

```lightjob-scope
lightjob/**
tests/test_note.py
tests/test_resume.py
tests/test_server.py
tests/test_lightjob.py
tests/test_readme.py
README.md
```

```lightjob-gate
timeout: 900
warm: true
fast: python -m unittest tests.test_note tests.test_resume -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
