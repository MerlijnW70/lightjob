# Normalize evidence/ prefix in lightjob-evidence and support evidence in job_deliver(clone=...)
Why: Writing `evidence/sample.html: ...` in a `lightjob-evidence` block caused `evidence_check` to look for `evidence/evidence/sample.html` inside the delivery tar. In addition, `job_deliver(clone=..., notes=...)` could not attach an `evidence/` directory, forcing workers to build manual delivery directories whenever a spec required evidence.

## Requirements
R1: In `lightjob/judge.py`, `parse_evidence(text)` strips a single leading `evidence/` or `evidence\` prefix from each parsed `<path>` before duplicate checking and storing `item["file"]` (and normalizes any backslashes after stripping or checks `not path` so `"evidence/: x"` is still refused as malformed). Existing validation for absolute paths, `..` traversal, malformed lines, empty blocks, and duplicate paths (including duplicates after prefix stripping such as `sample.html` and `evidence/sample.html`) remains enforced.
R2: In `lightjob/jobs.py`, `Lightjob.deliver(job_id, directory=None, clone=None, notes=None, evidence=None)` passes `evidence` to `deliver_clone(job_id, clone, notes, evidence=None)`. When `evidence is not None` without `clone`, raise `LightjobError("evidence goes with clone; a dir delivery holds its own evidence/")`. In `deliver_clone`, when `evidence is not None`, validate that `Path(_text(evidence, "evidence")).resolve()` is an existing directory (else raise `LightjobError(f"evidence {evidence_path} is not a directory")`) and copy its contents into `out / "evidence"` using `shutil.copytree` before calling `self._deliver_dir`.
R3: In `lightjob/server.py`, add optional string property `"evidence"` to the `job_deliver` tool schema in `TOOLS`, and pass `args.get("evidence")` in `call_tool`. Update `tests/test_deliver_clone.py` (`test_tool_takes_clone_and_notes`) to expect `["clone", "dir", "evidence", "job", "notes"]`.
R4: Add tests in `tests/test_evidence_deliver.py` verifying R1 (stripping `evidence/` and `evidence\`, refusing `evidence/: x`, refusing duplicate `a.png` + `evidence/a.png`), R2 and R3 (end-to-end `job_deliver(clone=..., notes=..., evidence=...)` followed by `job_judge` passing `checks["evidence"]`, refusing `evidence` without `clone`, and refusing a missing/non-directory `evidence` path).

## Edge cases
E1: Nested paths such as `evidence/shots/drop.png: ...` normalize to `shots/drop.png` and match `evidence/shots/drop.png` in the delivery tar.
E2: Passing `evidence` pointing to a regular file (not a directory) is refused by `deliver_clone` with `LightjobError`.

```lightjob-context
lightjob/judge.py#parse_evidence
lightjob/jobs.py#deliver
lightjob/jobs.py#deliver_clone
lightjob/server.py#call_tool
tests/test_deliver_clone.py#test_tool_takes_clone_and_notes
```

```lightjob-scope
lightjob/judge.py
lightjob/jobs.py
lightjob/server.py
tests/test_deliver_clone.py
tests/test_evidence_deliver.py
```

```lightjob-gate
timeout: 900
warm: true
fast: python -m unittest tests.test_evidence_deliver tests.test_evidence tests.test_deliver_clone tests.test_server -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
