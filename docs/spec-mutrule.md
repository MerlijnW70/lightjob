# Tell the worker how tests are judged; mutation on by default; fix the `*` comment false positive
Why: a worker that knows its added lines are mutated writes tests that pin them, and a Rust dereference is not a comment.

## Requirements
R1: `job_brief` `rules` gains one rule, placed after the rule about skipped tests: "Every added line in a language lightjob can mutate is mutated by the judge; each mutant your tests let survive is an open item that blocks a pass until the judge accepts it. Write tests that fail when any added line changes."
R2: The mutation check runs by default with n = 10 when the gate has no `mutants:` line. `mutants: <n>` sets n as before. `mutants: off` turns it off. Any other value is refused with a message naming the line.
R3: `job_brief` shows the effective mutation setting under `gate.mutants`: a number, or `"off"`.
R4: The comment scan flags a line starting with `*` only when it lies inside a `/* ... */` block, judged from the added and context lines of the same hunk. `//`, `///`, `//!` and `/*` keep counting as before. In Rust, `*slot = 1;` outside a block comment gives no item.
R5: Tests cover R1 to R4, including `*slot = 1;` in a `.rs` file (no item), and a ` * note` line inside an added `/* ... */` block (an item).

## Edge cases
E1: a gate with `mutants: off` and no added Python lines → no `checks.mutants` key.
E2: a gate without a `mutants:` line on a delivery with no added `.py` lines → `checks.mutants` with made 0.

```lightjob-scope
lightjob/**
tests/**
bench/**
```

```lightjob-gate
warm: true
mutants: off
python -m compileall -q lightjob tests bench
python -m unittest discover -s tests -v
```
