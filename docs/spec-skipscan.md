# Shortcut scan flags skip constructs, not the word
Why: job 17's required key `skipped_files` gave three false shortcut items.

## Requirements
R1: Near tests, the scan flags skip constructs: a call or decorator named `skip`, `skipTest`, `skipIf`, `skipUnless` or `xfail` (with or without a module prefix such as `unittest.`, `pytest.`, `self.`, `pytest.mark.`), `#[ignore`, `.skip(` in JavaScript or TypeScript, and `t.Skip(` in Go.
R2: The words `skip`, `disable` and `bypass` inside identifiers (`skipped_files`, `disabled`) or string literals are no longer flagged by themselves.
R3: All `SHORTCUT_MARKERS` keep working as before.
R4: Tests: `self.assertEqual(check["skipped_files"], [])` gives no item; `@unittest.skip("x")`, `self.skipTest("x")`, `@pytest.mark.xfail`, `it.skip(` and `t.Skip(` each give an item.

```lightjob-context
lightjob/judge.py:280-298
lightjob/judge.py:18-36
```

```lightjob-scope
lightjob/**
tests/**
```

```lightjob-gate
warm: true
fast: python -m unittest tests.test_lightjob -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
