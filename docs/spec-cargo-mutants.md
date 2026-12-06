# Mutation testing for Rust through cargo-mutants
Why: lightjob mutates only Python, so the Rust repositories it judges (grit, blendo) run with `mutants: off` and their tests are never shown to catch a broken line. cargo-mutants already does this well: on a small crate, `cargo mutants --in-diff <diff>` tested only the changed lines' 14 mutants in 7 s and found 7 the tests missed (a boundary `<` to `<=`, an untested function), writing each result to `mutants.out/outcomes.json`.

## Requirements
R1: The gate option `mutants` also accepts `cargo`. With it, `job_judge` (when apply, scope and gate passed) writes the delivery's diff against the base commit to a file and runs, in the judge's clone with the spec's `lightjob-env`, `cargo mutants --in-diff <that file> --no-shuffle --output <a directory under the job's work folder>`, followed by `--` and the words of the gate option `mutants-args` when the spec gives one (for example `mutants-args: --release --test ink`).
R2: With `mutants: cargo`, `mutants-budget` may be from 1 to 3600 seconds (default 600). When the run passes the budget, lightjob stops its process tree and uses the outcomes written so far; the record says it was stopped.
R3: lightjob reads `outcomes.json`: each outcome whose `summary` is `MissedMutant` becomes an open item of kind `mutant` with `file`, `line` (the mutant's start line), `text` (the mutant's `name`) and `verdict` `survived`, as Python survivors are; `CaughtMutant` and `Timeout` count as killed, `Unviable` as unviable. The check `mutants` records made, killed, survived, unviable, the seconds and the cargo-mutants version, and passes whenever cargo-mutants ran, as the Python check does.
R4: The check `mutants` fails, naming the cause, when cargo-mutants is not installed (the message gives `cargo install cargo-mutants`), when it exits with an error before testing any mutant, or when `outcomes.json` is missing or unreadable.
R5: A diff that changes no `.rs` file gives a passing check with 0 made, without running cargo-mutants.
R6: The README's gate-option table lists `mutants-args` and says `mutants` takes `cargo` (as `tests/test_readme.py` requires).
R7: Tests use a fake `cargo` program placed first on `PATH` that records its arguments and writes a given `outcomes.json`, so they need neither Rust nor cargo-mutants: the exact arguments of R1 with and without `mutants-args`; a missed, a caught, a timeout and an unviable outcome mapped as R3 says; each failure of R4; R5; a run stopped by the budget using the outcomes written so far; and `mutants: cargo` together with a budget over 600 parsed while `mutants: 3` keeps the old limit of 600.
R8: notes.md gives the result of one real run of the new check on a tiny crate on this machine, as the gate log or a log in the delivery shows it.

```lightjob-context
lightjob/mutants.py#mutation_check
lightjob/judge.py#parse_spec
lightjob/judge.py#judge_delivery
```

```lightjob-scope
lightjob/judge.py
lightjob/mutants.py
lightjob/cargomutants.py
tests/test_cargo_mutants.py
README.md
```

```lightjob-gate
warm: true
fast: python -m unittest tests.test_cargo_mutants -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
