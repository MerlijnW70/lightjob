# Sharper lint: warn about tests that pin what the spec changes, not about every name
Why: lint's `outside` warning was noise 7 times in 8 on 2026-12-06 (names a spec only reads, `README.md`, `bench/`), and in another project it warned about the JavaScript builtin `Error` and about names a job imports without changing them. The one real hit (job 58) was a test comparing `job_close`'s whole result to a literal dict, and lint missed the real failures of jobs 51 and 53: a test listing every `job_*` tool by name, which a new tool must join.

## Requirements
R1: The code `outside` is removed and replaced by the two codes of R2 and R3. Each still gives line, text, hint and up to 5 files, and is reported whether or not the file is in the scope; the hint says "add it to the scope" for a file outside the scope and "allow that test to change in the requirements" for one inside.
R2: Code `pinned`: a code name the spec writes (R4) that occurs, outside string literals, in a test function (Python `def test...`, Rust `fn` under `#[test]`, JavaScript `test(`/`it(` block) of a test file the gate runs, where that function also asserts equality with a literal: a dict, list, set, tuple, number or string literal as an argument of `assertEqual`, `assert_eq!`, `assert.equal`/`assert.deepEqual`/`assert.strictEqual`, or `expect(...).toEqual/toBe`.
R3: Code `enumeration`: the spec writes a code name that does not occur in the repository at the commit, and a test file has one line, or one bracketed list, holding at least 3 distinct names that occur in the repository and share the new name's prefix up to and including its first `_` (at least 3 characters before it). The warning names the new name and the files.
R4: A code name is an inline code span outside fenced blocks that holds `::`, or `_` between letters or digits, or a lower-case letter followed by an upper-case one (`sampleField`, `WalkDir`); at least 4 characters; no `/` or space; not a file name in the repository. `Error`, `HEAD`, `JSON` and `README.md` are not code names. Names listed in the spec's `lightjob-context` block are read, not changed, and never give `pinned`.
R5: Test files and the rule for which tests the gate runs are lint's existing ones (`untested`), extended with JavaScript `*.test.js`, `*.spec.js` and files under `test/` or `tests/` run by `node --test` or `npm test`.
R6: Tests replay real cases from fixture copies under `tests/fixtures/lint/` (the spec text and the files involved, as they were at the named commit of F:/lightjob, built into a temporary repository by the test): job 51's spec at 3131f89 and job 53's at 9102333 give `enumeration` for the new tool names in `tests/test_lightjob.py`; the specs at 48660bc, 7411ef5, 7a78a3b and ad113ef give no `pinned` (their names occur in tests only inside string literals, such as the tools/list name list) and no `enumeration`. A test file whose path the spec's requirements name gives neither code; the spec itself and `docs/**` do not count as occurrences in R3. Two synthetic JavaScript cases from the other project: a spec naming `Error` gives nothing, and a spec naming `sampleField` and `predictOrbit` that a job imports from `src/physics.js` (outside the scope, with a test that only calls them) gives nothing, while a test there asserting `expect(predictOrbit(1)).toEqual([1, 2])` gives `pinned`.
R8: `job_lint`'s description in `server.py` names the new codes instead of `outside`.
R7: lint's existing tests of `outside` in `tests/test_lint.py` are replaced by tests of R2-R4; every other existing test is unchanged and the earlier lint job's bound of 5 s on a repository of 5000 files still holds.

```lightjob-context
lightjob/lint.py#outside_warnings
lightjob/lint.py#is_name
lightjob/lint.py#untested_warnings
lightjob/lint.py#is_test_file
```

```lightjob-scope
lightjob/lint.py
lightjob/server.py
tests/test_lint.py
tests/fixtures/lint/**
docs/spec.md
README.md
```

```lightjob-gate
warm: true
fast: python -m unittest tests.test_lint -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
