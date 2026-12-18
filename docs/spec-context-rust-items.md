# Resolve Rust enum, const, static, trait, and type items in lightjob-context
Why: Rust specs frequently reference `pub enum`, `pub const`, `pub static`, `pub trait`, and `pub type` contracts via `path#Symbol` in `lightjob-context`, which currently fails because `BRACE_DEF` only matches `fn`, `struct`, `impl`, `class`, and `function`.

## Requirements
R1: In `lightjob/context.py`, update `BRACE_DEF` so brace-language `#name` resolution matches `enum`, `const`, `static`, `trait`, and `type` declarations in addition to `fn`, `struct`, `impl`, `class`, and `function`, while skipping lines whose first non-whitespace characters are `//`.
R2: `context.resolve` and `context.context_items` resolve single-line `const`/`static`/`type` items (`pub const FIXED_DT: f32 = 1.0 / 60.0;`, `pub type NodeId = u16;`, `pub static COUNT: usize = 0;`), multi-line bracketed or braced `const` initializers (including arrays with internal `[u8; 4]` semicolons), `enum` blocks (`pub enum State { Idle = 0, Walk = 1 }`), `trait` blocks, `pub const fn` functions, and JavaScript `export const` items cleanly through `brace_end`.
R3: Add tests in `tests/test_context.py` verifying R1 and R2 across Rust `enum`, single-line `const`, multi-line array and struct `const`, `static`, `trait`, `type`, `const fn`, JavaScript `export const`, and a commented `// pub enum Ignored {}` line (which must raise `LightjobError`). Keep all existing tests in `tests/test_context.py` passing without altering their existing expectations.

## Edge cases
E1: A line `// pub const HIDDEN: i32 = 1;` is ignored by `definition` and raises `LightjobError` when requested via `#HIDDEN`.
E2: A `pub const fn answer() -> i32 { 42 }` line resolves via `#answer` and does not match `#fn`.
E3: A multi-line array constant `pub const LUT: [u8; 2] = [\n    1,\n    2,\n];` resolves through its closing `];` line rather than stopping at the `;` inside `[u8; 2]`.

```lightjob-context
lightjob/context.py#definition
lightjob/context.py#brace_end
```

```lightjob-examples
context_items(repo, commit, ["src/lib.rs#FIXED_DT"])[0]["text"] => "pub const FIXED_DT: f32 = 1.0 / 60.0;"
context_items(repo, commit, ["src/lib.rs#State"])[0]["text"] => "pub enum State {\n    Idle = 0,\n    Walk = 1,\n}"
```

```lightjob-scope
lightjob/context.py
tests/test_context.py
```

```lightjob-gate
timeout: 300
warm: true
mutants: 8
mutants-budget: 120
fast: python -m unittest tests.test_context -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
