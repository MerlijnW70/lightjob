# job_lint: warnings on a spec before it is posted
Why: in blendo jobs 40-50 the workers did what the specs said, and the specs were wrong: two requirements that contradicted each other, a scope that left out tests that had to change, a gate that did not run tests of the code it changed. Some of these can be seen in the spec and the repository before any work starts, at no token cost.

## Requirements
R1: A new tool `job_lint` with `spec`, `repo` and `commit` reads the spec's text from disk and the repository at `commit`, and returns a list of warnings, each with `code`, the spec's line number (the first line of an item that spans several), the text it is about, and a hint saying what would fix it. It changes nothing and never errors on a spec's content. When the disk text is not in `commit` or differs from it, it adds a warning `uncommitted` and runs every other check on the disk text.
R2: The refusals `job_post` makes on a spec's text (parsing, brief, context, and the block checks such as evidence's) come from one validation function that `check_spec` and `job_lint` both call; in `job_lint` each refusal is a warning `invalid` with the refusal's message.
R3: `job_post`, and `job_answer` when it pins a version, run the same checks and return the list as `warnings`; a spec with warnings is still posted. Warnings are not stored.
R4: Code `vague`: a requirement or edge-case line holding, as a whole word in any case and outside backticks, a word of a fixed list (at least `slow`, `smooth`, `nice`, `good`, `better`, `robust`, `properly`, `appropriate`, `reasonable`, `simple`, `easy`, `user-friendly`, `mooi`, `snel`, `goed`), and no digit once its leading label and its requirement references are left out.
R5: Code `untested`: a test file at the commit (Rust `**/tests/*.rs`; Python `test_*.py` under a directory named `tests`) whose text holds, as a whole word, the stem of a file matching the scope, leaving out the stems `lib`, `main`, `mod` and `__init__`, when no gate command runs it. Gate commands are split with `shlex.split(posix=True)` and at `&&` and `;`; `fast:` and option lines are not gate commands. A cargo test command runs every Rust test file unless it has `--test` (then the named stems only) or only `--lib`, `--bins` or `--doc` (then none). A unittest command runs a file when it is `discover` and the file is under its `-s` directory (default `.`) and fits its `-p` pattern or second positional argument (default `test*.py`), or when it names the file's module.
R6: Code `outside`: a name the spec writes in an inline code span outside fenced blocks that holds `::` or `_` or mixes lower and upper case, is at least 4 characters, has no `/` or space and is not a file name in the repository, and appears as a whole word, case-sensitive, in a file at the commit that matches no scope glob, other than the spec and `docs/**`: one warning a name, listing up to 5 such files.
R7: Code `ref`: a line outside fenced blocks that refers to a requirement or edge case the spec does not define.
R8: Only blobs of at most 1 MiB with no NUL byte in their first 8 KiB are read, listed with `git ls-tree -r -z -l`, through one `git cat-file --batch` process on binary pipes with paths as UTF-8 bytes; each blob is read at most once a call, which a test double counting reads checks.
R9: Each check is tested with a spec and a repository that trigger it and one that does not, including blendo's case (a law file in scope and a server test naming the same stem, missing from a cargo `--test` gate), grit's case (a constant named in the spec and used in a test outside the scope), a non-ASCII path, a CRLF blob, a binary file skipped, and a spec not yet committed.
R10: The tool count in `tests/test_server.py` and in `server.py`'s unknown-tool message (now `eleven`) is updated to the new count; no other existing test changes.
R11: The suite takes at most 5 s longer than at the base commit, both measured the same way on the same machine one after the other; notes.md gives both times.

## Edge cases
E1: A spec with no warnings → an empty list. lightjob's own spec for this job gives no `untested` warning.
E2: A repository of 5000 small files (the test may build it with `git fast-import`): `job_lint` finishes within 5 s.

```lightjob-context
lightjob/jobs.py#check_spec
lightjob/jobs.py#post
lightjob/judge.py#parse_spec
lightjob/judge.py#spec_items
lightjob/judge.py#glob_regex
```

```lightjob-scope
lightjob/**
tests/**
docs/spec.md
```

```lightjob-gate
warm: true
fast: python -m unittest tests.test_lightjob -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
