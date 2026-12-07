# job_resume: where a job stands and what comes next, from lightjob's state alone
Why: after a Claude Code `/clear` the conversation is gone, and today the next step of a job is rebuilt from `job_status`'s full history or from memory; commits of jobs 49 and 50 named them "job 13" and "job 14", a number carried by hand that had drifted. `job_resume` gives a fresh context the job's identity and its next action, computed only from stored state, in a bounded size.

## Requirements
R1: A new tool `job_resume` with one optional argument `job` (job id) and one optional argument `repo` (a path), served by a new method `Lightjob.resume(job_id=None, repo=None)`. Giving both is refused. It changes no file under the state directory and starts no process.
R2: With `job`, it answers a JSON object with exactly these keys: `job`, `title`, `state` (as `Lightjob.state`), `repo`, `spec` (`{"rel", "version", "commit"}`: `rel` and `commit` of the last entry of `Lightjob.versions(job)`, `version` its 1-based number, the list's length), `state_dir` (the resolved state root), `rounds` (number of deliveries), `next` (R4), `open_questions` (list of `{"id", "text"}` of questions without an answer), `open_items` (R5), `last_fail_reason` (reason of the newest failing verdict, or null), `closed_reason` (or null), `judging` (`{"delivery", "seconds"}` while a judging runs, `{"delivery", "failed": true}` when `_judging` answers `failed` for the latest delivery, else null; it uses `_judging` itself, so `stale_seconds` decides staleness exactly as for `job_judge`, and a delivery with a report is never failed).
R3: Without `job`, it answers `{"jobs": [...]}` with one entry `{"id", "title", "state", "repo", "next"}` per unfinished job, in id order. A job is unfinished unless it is closed, or paid with no merge due (R6). With `repo`, only jobs whose recorded repo is the same directory are listed; paths compare after `Path.resolve()` and `os.path.normcase`, so `F:/x`, `f:\x` and a relative path to it match.
R4: `next` is `{"tool", "who", "why"}`, where `who` is `poster` or `worker` and `why` is one sentence naming the delivery number where one exists. Decided in this order, first match wins:
- closed: `{"tool": null, "who": null}`, why gives the closed reason;
- paid and a merge due (R6): `job_merge`, poster;
- paid: `{"tool": null, "who": null}`;
- an open question: `job_answer`, poster, naming the question ids;
- a judging runs: `job_judge`, poster, naming the delivery and its seconds;
- a judging failed: `job_judge`, poster, saying the failure is reported and a new judging starts;
- state `open`: `job_brief`, worker, saying: read the brief, work in a clone, run `job_gate`, then `job_deliver`;
- state `delivered`: `job_judge`, poster;
- state `judged`: `job_verdict`, poster, naming how many open items need an answer;
- state `failed`: `job_deliver`, worker, saying round n+1 answers the last fail reason;
- state `passed`: `job_pay`, poster.
R5: `open_items` lists the open items of the latest delivery's report while the job is `judged`, else is empty. Each entry is `{"id", "kind", "refs", "text"}`, where `refs` is the item's `refs` or `[]` when it has none (only deviation items have refs), at most 10 entries, and `text` is cut to at most 160 characters; a cut text is its first 157 characters followed by `...`, so N counts the `...`. At most 20 entries are listed; when the report has more, the answer gains `"more_items": <count not listed>`. `job_inspect` stays the way to read an item whole.
R6: `Lightjob.pay` sets `job["merge_due"] = True` when the job has no merge with `merged` true and `False` when it has one (merge then pay), and a successful `Lightjob.merge` sets `job["merge_due"] = False`. A job without the key (every job paid before this change) has no merge due. Neither changes its answer to the caller or the ledger.
R7: `title` is cut to 200 characters, question texts to 200, and `last_fail_reason`, `closed_reason` and the closed reason inside `next.why` to 300, the R5 way. The answer of `job_resume` with `job` is then at most 10000 characters as `server.dumps` writes it, for any job, including one with 10 rounds, 50 open items of 2000 characters each, 10 open questions of 500 characters each and fail and close reasons of 2000 characters and a title of 1000, all ASCII text, with state, repo and spec paths shorter than 200 characters.
R8: The tool schema lists `job` and `repo` with no required argument; the README's tool table gains a `job_resume` row; the unknown-tool error says `fifteen job_ tools` and its test in `tests/test_server.py` and the tool name list in `tests/test_lightjob.py` are updated to match.
R9: Tests in `tests/test_resume.py` reach every row of R4 through the real API (`post`, `deliver`, `judge` or `judge_start`, `verdict`, `pay`, `merge`, `question`, `close`) on a git repository made in a temporary directory, as the existing tests do; only the running and the failed judging may be made by writing the status file. They also cover: both arguments refused; `repo` matching with a different case and with a relative path, and excluding another repo's job; R6 for pay then merge, merge then pay, and a job without the key; the R5 cut, the 20-entry cap and `more_items`; the R7 bound; and that `resume` leaves every file under the state directory byte-for-byte unchanged.

## Edge cases
E1: An unknown or invalid job id is refused with the same message `Lightjob.status` gives today.
E2: A state directory with no jobs answers `{"jobs": []}`.
E3: A passed job with an open question answers `job_answer`, not `job_pay`.
E4: An unreadable `job.json` makes `resume` raise the error `Lightjob.status` raises for it; no job is skipped silently.
E5: A job paid but never merged stays listed by R3 with `job_merge` until it is merged; that is intended.

```lightjob-context
lightjob/jobs.py#state
lightjob/jobs.py#status
lightjob/jobs.py#_judging
lightjob/jobs.py#judging
lightjob/jobs.py#pay
lightjob/jobs.py#merge
lightjob/jobs.py#question_rows
lightjob/jobs.py#versions
lightjob/server.py#call_tool
lightjob/server.py#tool_result
README.md:66-84
```

```lightjob-scope
lightjob/**
tests/test_resume.py
tests/test_server.py
tests/test_lightjob.py
tests/test_readme.py
README.md
```

```lightjob-gate
timeout: 900
warm: true
fast: python -m unittest tests.test_resume -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
