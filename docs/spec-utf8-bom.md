# Strip leading UTF-8 BOM in context, lint, and mutants

Why: Files saved with a UTF-8 BOM (`\xef\xbb\xbf`, common on Windows) break `lightjob-context` symbol lookup on line 1, `job_lint` declaration parsing, and `mutants.file_mutants` AST parsing.

## Requirements

R1: In `lightjob/context.py`, strip a single leading `\ufeff` from `shown.stdout` in `resolve` before calling `splitlines()`, so `path#symbol` and `path:1-N` work identically on UTF-8 BOM files without leaving `\ufeff` in the returned text.
R2: In `lightjob/lint.py`, decode text blobs in `Tree.read` and spec bytes in `warnings` with `"utf-8-sig"` (with `errors="replace"`), so BOM-prefixed source, test, and spec files parse declarations and compare committed vs on-disk spec text cleanly.
R3: In `lightjob/mutants.py`, decode `data` with `"utf-8-sig"` in `file_mutants` for AST parsing and line mutation while keeping `hashlib.sha256(data).hexdigest()` on the raw input bytes.
R4: Add `tests/test_utf8_bom.py` covering R1 through R3 and E1 through E3.

## Edge cases

E1: `context.resolve` on a committed Python file starting with UTF-8 BOM (`b"\xef\xbb\xbfdef greet():\n    return 1\n"`) resolves `mod.py#greet` and returns `"def greet():\n    return 1"` without `\ufeff`.
E2: `lint.lint` on a committed BOM-prefixed spec referencing a BOM-prefixed source file reports `[]` (no `uncommitted` and no `invalid` warning).
E3: `mutants.file_mutants` on a BOM-prefixed Python file produces valid compiling mutants whose `sha256` equals `hashlib.sha256(raw_bytes).hexdigest()`.

```lightjob-context
lightjob/context.py#resolve
lightjob/lint.py#read
lightjob/lint.py#warnings
lightjob/mutants.py#file_mutants
```

```lightjob-scope
lightjob/context.py
lightjob/lint.py
lightjob/mutants.py
tests/test_utf8_bom.py
```

```lightjob-gate
timeout: 300
warm: true
mutants: 6
mutants-budget: 120
max-diff: 150
fast: python -m unittest tests.test_utf8_bom tests.test_context tests.test_lint tests.test_mutants -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
