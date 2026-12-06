# Remove a job's warm clone once the job is finished
Why: warm clones of finished jobs are never used again but stay on disk; on 2026-12-06 they held 22 GB of the 22 GB state directory (Rust `target/` directories kept by `keep:`, 1-2 GB a job), and every new Rust job adds more.

## Requirements
R1: `job_pay` and `job_close`, after they have recorded their result, remove the job's warm clone directory (`<job>/warm`) when it exists. Deliveries, reports, logs, merges and the ledger are kept.
R2: The removal also removes read-only files (as git leaves in `.git/objects`). When it still fails, the tool's result carries `cleanup` naming the path and the error, and the payment or closing stands; nothing is raised.
R3: The result of `job_pay` and `job_close` gives `freed_bytes`, the size of what was removed (0 when there was no warm clone).
R4: Tests: a paid job and a closed job each lose a warm clone holding a read-only file and keep their deliveries, reports and logs, with `freed_bytes` equal to the files' sizes; a removal made to fail (a test double for the removal) leaves the payment recorded and names the path in `cleanup`; a job without a warm clone reports 0.
R5: The exact-dict assertion of `test_close_records_the_reason_and_time_and_returns_the_summary` in `tests/test_lightjob.py` gains `freed_bytes`; no other existing test changes.

```lightjob-context
lightjob/jobs.py#pay
lightjob/jobs.py#close
lightjob/merging.py#remove_tree
```

```lightjob-scope
lightjob/jobs.py
lightjob/merging.py
tests/test_warm_cleanup.py
tests/test_lightjob.py
docs/spec.md
```

```lightjob-gate
warm: true
fast: python -m unittest tests.test_warm_cleanup -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
