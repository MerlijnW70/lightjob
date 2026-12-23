# Scan every added line and show every applied patch

Why: a delivery can hide lines from the judge: an added line that starts with `++ ` ends the scan of its file, a `.gitattributes` with `-diff` empties the diff, lone carriage returns join lines, the gate can move HEAD before the diff is taken, patches in a subfolder are applied but not shown by `job_inspect`, and a deviation under a sub-heading is dropped.

## Requirements

R1: In `lightjob/judge.py`, `new_lines` reads a line that starts with `+++ ` as an added line while the current hunk, by the counts in its `@@` header, still has new lines left. Diffs without `@@` counts read as they do now.
R2: A new function `delivery_diff(cwd, base)` in `lightjob/judge.py` returns the diff of `base` to HEAD that `judge_delivery` uses, with the options used there now. For each changed path that git calls binary, the diff also holds its `--text` diff when its suffix is in `PYTHON_SUFFIXES` or `C_STYLE_SUFFIXES`, or when its content at HEAD has no NUL byte in the first 8000 bytes. Other binary files add no lines.
R3: `delivery_diff` keeps lone carriage returns and turns `\r\n` into `\n`. `new_lines` yields each piece of a line between lone carriage returns as an item of its own with the number of that line, and `diff_stats` counts each piece as a line.
R4: `judge_delivery` takes the changed paths and the diff before it runs the first gate command, and passes that diff to the scans, `max-diff` and the mutation check.
R5: A new function `delivered_patches(tar_path)` in `lightjob/judge.py` returns the name and bytes of each patch in the order `unpack_delivery` applies them, and `unpack_delivery` uses it. In `lightjob/inspecting.py`, `inspect_diff` reads the patches through it instead of from `files/patches`, turns `\r\n` into `\n` and keeps lone carriage returns. It refuses, naming the recorded and the found sha256, when the tar no longer hashes to the `sha256` of the delivery. `inspect_item` does not change.
R6: In `deviation_lines`, a heading deeper than the `Deviations` heading does not end the section. Each deviation line under such a sub-heading is returned as the text of the sub-heading, `: ` and the line, and a sub-heading with no line under it is returned as its own text. A heading with the text `Deviations` starts the section also when it lies inside a fenced block or after a fence that is never closed, and a fence opened before it no longer counts, so a broken fence never hides a deviation. In a fenced block that opens inside the section, a line that starts with `#` is not a heading, except a heading `Deviations` that is not deeper than the open one.
R7: `SKIP_CONSTRUCT` also matches, near test code, `SkipTest(`, `importorskip(`, `skipif(` and `mark.skip`, `mark.skipif` and `mark.xfail` without a decorator sign.
R8: `C_STYLE_SUFFIXES` also holds `.tsx`, `.jsx`, `.mjs`, `.cjs`, `.cc`, `.hpp`, `.cs`, `.kt` and `.swift`, and `PYTHON_SUFFIXES` also holds `.pyi`.
R9: `fenced_block` skips a block that lies inside a fence of more backticks, and `parse_spec` refuses a `timeout` that is not finite with the message it gives for a non-positive one.
R10: Add `tests/test_scan_every_line.py` with a test for each of R1 to R9 and E1 to E8. No assertion of an existing test is removed or loosened.

## Edge cases

E1: A delivery that adds `src/b.py` with the lines `++ 0`, `# note` and `x = 1` has an open item for the comment on line 2.
E2: A delivery that adds `src/.gitattributes` with `*.py -diff` and a commented `src/b.py` has an open item for the comment, and `max-diff: 1` fails.
E3: A delivery that adds a PNG file with NUL bytes has no open item for it, and it adds nothing to `max-diff`.
E4: A `src/b.py` whose 3 lines end in lone carriage returns, the second a comment, gives a comment item and counts as 3 added lines.
E5: A gate command that runs `git reset --soft HEAD~1` in the clone does not change the open items of the report.
E6: A delivery directory with `patches/0001-a.patch` and `patches/more/0002-b.patch` shows the files of both in `job_inspect` with `diff` true, and an edit of `files/patches/0001-a.patch` after the delivery does not change that answer.
E7: `deviation_lines("## Deviations\n### R3\nNot built.\n")` returns `["R3: Not built."]`, and `## Deviations` followed by `### R3` and `none` returns an empty list.
E8: Notes with a fence that is never closed before `## Deviations`, and notes with a fenced `lightjob-gate` block inside another block of three backticks before it, return the line `R3: not built.` of that section and nothing of a later `## Gate` section. A `# run` line in a closed fence inside the section does not end it.

```lightjob-context
lightjob/judge.py#new_lines
lightjob/judge.py#diff_stats
lightjob/judge.py#judge_delivery
lightjob/judge.py#unpack_delivery
lightjob/judge.py#deviation_lines
lightjob/judge.py#fenced_block
lightjob/judge.py#parse_spec
lightjob/judge.py#git
lightjob/inspecting.py#inspect_diff
```

```lightjob-scope
lightjob/judge.py
lightjob/inspecting.py
tests/test_scan_every_line.py
```

```lightjob-gate
timeout: 600
warm: true
mutants: 8
mutants-budget: 180
max-diff: 500
fast: python -m unittest tests.test_scan_every_line tests.test_lightjob tests.test_inspect tests.test_diff_size tests.test_gate_preflight tests.test_mutants -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
