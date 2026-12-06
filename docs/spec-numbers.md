# Numbers in notes.md must come from a log
Why: the brief tells workers to write only numbers from commands they ran, but nothing checks it: a measured time, a test count or a percentage in notes.md is taken on trust, and a model that makes one up passes unnoticed.

## Requirements
R1: `job_judge` finds every measured number in the delivered notes.md: a number followed by a unit (`s`, `ms`, `%`, `KB`, `KiB`, `MB`, `MiB`, `GB`, `GiB`, `x`, `fps`, `tests`, `files`, `frames`), allowing a space between them, outside fenced code blocks.
R2: A number is backed when the same digits (the same text, so `13.7` matches `13.7` but not `13.70`) occur in the delivered gate.log or in a log of the judge's own gate run of this delivery.
R3: Each unbacked number becomes an open item of kind `number` placed after the deviations and before the evidence items, with `file` `notes.md`, the line number, and `text` holding the number, its unit and the line it is on. Repeated equal numbers on one line give one item.
R4: An item of kind `number` is answered like any other; it is not a failed check, and a delivery with only answered `number` items can pass.
R5: Requirement and edge-case ids (an R or E followed by digits), commit ids, and numbers in a heading line are never counted.
R6: Tests: R1-R5, including a number backed by the delivered gate.log, one backed only by the judge's own gate log, an unbacked `1.35 s` giving an item with its line, `100 %` and `404 tests` handled, a fenced block ignored, and the existing open-item order and ids of deliveries without unbacked numbers unchanged.

```lightjob-context
lightjob/judge.py#judge_delivery
lightjob/judge.py#deviation_lines
```

```lightjob-scope
lightjob/judge.py
lightjob/numbers.py
tests/test_numbers.py
```

```lightjob-gate
warm: true
fast: python -m unittest tests.test_numbers -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
