# Evidence: deliveries carry images the judge must look at
Why: in blendo every test of the ink law passed while the drops on screen were diamonds: tests measure what the spec writes, not what the person wants to see. For visual work the judge must look at the result, and the record must show what it saw.

## Requirements
R1: A spec may hold a fenced block `lightjob-evidence`, one item a line: `<path>: <what it must show>`, split at the first `": "`, the path relative to the delivery's `evidence/` directory, using `/`.
R2: `job_judge` adds a check `evidence` when the spec version has the block: it reads presence, size and sha256 of each listed file from the delivery's tar (exact case), and fails when a listed file is missing, empty, or over 20 MiB, naming the file. It runs whether or not the patches apply.
R3: For every listed file present, the report adds an open item of kind `evidence` with `file` (the listed path), `text` (the line's description), the file's sha256 and its absolute path in the job store for viewing.
R4: `job_judge`'s MCP answer returns each evidence file that is a png, jpg or gif as image content beside the report, so the judge sees it in the same answer.
R5: `job_verdict` refuses a pass when the `evidence` check failed. An accepting answer to an `evidence` item needs a `why` of at least 20 characters that is not the line's description; otherwise it is refused, naming the item. Rejecting answers keep today's rule.
R6: job_brief shows the evidence the spec asks for and that it goes in `evidence/` of the delivery.
R7: Specs without the block, and ledgers written before this change, behave as before; open items of every kind keep the `file` and `text` keys `server.py` reads.
R8: Tests: R1-R7 and E1-E2, including a missing file failing the check and blocking a pass, a binary png becoming an item with the right sha256 and returned as image content, a binary file delivered unchanged in `evidence/`, and a too-short or copied answer refused.
R9: The suite takes at most 2 s longer than at the base commit, both measured the same way on the same machine one after the other; notes.md gives both times.

## Edge cases
E1: A listed path that leaves `evidence/` → `job_post` refuses the spec, naming the line: `..` or `.\..` parts with `/` or `\`, an absolute path (`/x`, `\x`, `C:\x`, `C:x`, `\\host\x`), or a path listed twice.
E2: An evidence block with no item → `job_post` refuses the spec, naming the block.

```lightjob-context
lightjob/jobs.py#judge
lightjob/jobs.py#verdict
lightjob/jobs.py#brief
lightjob/judge.py#parse_spec
lightjob/judge.py#judge_delivery
```

```lightjob-scope
lightjob/**
tests/**
docs/spec.md
```

```lightjob-gate
warm: true
fast: python -m unittest tests.test_lightjob -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
