# Suppress read-only context warnings, fix call-suffix enumeration, and add size warning in job_lint
Why: Specs referencing frozen upstream structs, enums, fields, or associated constants in `lightjob-context` (by range or `#Symbol`), or referencing existing tools with call/index syntax like `job_gate(full=true)`, currently trigger noisy false-positive `pinned` and `enumeration` warnings; and `job_lint` gives no pre-post `size` warning when a spec sets `max-diff` above 1000 lines or enables `mutants: cargo` on a large existing Rust scope.

## Requirements
R1: Keep `lint.context_names(text)` unchanged in signature and behavior. Add `lint.declared_names(snippet, path)` returning a `set` of identifiers declared inside `snippet`: for `.py` files, `def`/`async def`/`class` names and top-level or class-level `NAME = ...` targets; for brace languages (`.rs`, `.js`, `.ts`, etc.), `fn`/`struct`/`enum`/`const`/`static`/`trait`/`type`/`class`/`function` names, struct fields (`field: Type`), and enum variants (`Variant = ...`, `Variant,`, `Variant(...)`, `Variant {`), never matching arbitrary identifiers merely called inside a function body.
R2: Add `lint.context_read_names(tree, text)` returning `context_names(text)` unioned with `declared_names` from every valid `path:start-end` range and `path#name` definition in `lightjob-context` (batch-reading unique referenced paths in one `tree.read` call, and making 0 `tree.read` calls when no `lightjob-context` block exists). When a Rust `path#Name` ref resolves a `struct` or `enum`, also extract `declared_names` from any `impl Name` or `impl<...> Name` block in that same file.
R3: Add `lint.is_read(name, read)` stripping any trailing call or index suffix (`base = re.split(r"[(\[]", name, 1)[0]`) and returning `True` when `name in read` or `base in read`, or when `"::"` is in `base` and either `base.split("::")[0]` or `base.split("::")[-1]` is in `read`, or when `"."` is in `base` and `base.split(".")[-1]` is in `read`. Use `is_read(name, context_read_names(tree, text))` inside `pinned_warnings`.
R4: In `enumeration_warnings`, strip any trailing call or index suffix (`base = re.split(r"[(\[]", name, 1)[0]`) before checking `ENUM_PREFIX.match(base)` and `occurs(base)` so existing names written as `job_gate(full=true)` or `job_brief["gate"]` are not flagged as new enumeration entries.
R5: Add `SIZE_RS_LINES = 600`, `SIZE_MAX_DIFF = 1000`, and `size_warnings(tree, rows, scope, gate)` in `lightjob/lint.py`, invoked by `warnings(...)` when `gate` parses cleanly:
  - When `gate.mutants == "cargo"`, sum line counts of non-test `.rs` files in `tree.paths` matching `scope` (reading only those files when `gate.mutants == "cargo"`). If the sum exceeds `SIZE_RS_LINES` (600), emit a `"size"` warning on the `mutants: cargo` gate line naming the line count and advising to split the scope or raise `mutants-budget`.
  - When `gate.max_diff is not None` and `gate.max_diff > SIZE_MAX_DIFF` (1000), emit a `"size"` warning on the `max-diff:` gate line noting it exceeds 1000 lines.
R6: Add tests in `tests/test_lint.py` covering R1–R5: range and `#Symbol` context suppression (including Rust `enum` variants, `struct` fields, `impl Type` constants, `Type::CONST`, `obj.field`, and `Type::new(arg)`), verifying a sibling function merely called inside a context function body is still warned as `pinned`, verifying `job_gate(full=true)` and `job_brief["gate"]` do not trigger `enumeration`, and verifying `size` warnings trigger above 600 scoped `.rs` lines (with `mutants: cargo`) and above `max-diff: 1000` (and do not trigger at or below those thresholds). Keep all existing `tests/test_lint.py` tests passing without changing their existing expectations.

## Edge cases
E1: A spec with no `lightjob-context` block makes 0 extra `tree.read` calls in `context_read_names`.
E2: A spec with `mutants: cargo` whose scoped non-test `.rs` files total exactly `600` lines produces no `"size"` warning; `601` lines produces 1 `"size"` warning.
E3: A spec with `max-diff: 1000` produces no `"size"` warning; `max-diff: 1001` produces 1 `"size"` warning.

```lightjob-context
lightjob/lint.py#context_names
lightjob/lint.py#pinned_warnings
lightjob/lint.py#enumeration_warnings
lightjob/lint.py#warnings
lightjob/context.py#definition
```

```lightjob-examples
is_read("MaterialId::ASHLAR_STONE", {"MaterialId"}) => True
is_read("input.torch_toggle", {"torch_toggle"}) => True
is_read("tool_beta", {"tool_alpha"}) => False
```

```lightjob-scope
lightjob/lint.py
tests/test_lint.py
```

```lightjob-gate
timeout: 300
warm: true
mutants: 8
mutants-budget: 180
max-diff: 450
fast: python -m unittest tests.test_lint -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
