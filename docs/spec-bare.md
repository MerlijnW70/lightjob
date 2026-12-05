# lightjob job: no comments, no docstrings, no doc files; the judge enforces it

lightjob (this repository, commit c4ce0c1) is to carry no comments and no documentation. The code and the tests say what it does. The judge must also refuse deliveries that add comments.

## Requirements

- Remove every `#` comment and every docstring from `lightjob/*.py` and `tests/*.py`. A shebang line is not a comment.
- Remove `README.md`. In `pyproject.toml`, keep only what installing and running needs. A `readme` field must not point to a removed file.
- The shortcut scan in `job_judge` gains one marker kind, `comment`. It flags every added line whose text, after leading spaces, starts with `#`, `//`, `///`, `//!`, `/*` or `*` in a source file, and every added line that opens a Python docstring: a line starting with `"""` or `'''` after a `def`/`class` line, or as a module's first statement. Source files are those ending in `.py`, `.rs`, `.js`, `.ts`, `.c`, `.h`, `.cpp`, `.go` or `.java`. Each hit becomes an open item, as the other markers do.
- A spec can turn the comment marker off with a line `comments: allowed` in its `lightjob-gate` block. Then no comment items are made.
- Tests cover:
  - an added `// note` in a `.rs` file and an added `# note` in a `.py` file, which become comment items;
  - an added docstring;
  - `comments: allowed`, which gives no comment item;
  - a string literal holding `#` inside code, which gives no item;
  - a repository-wide check that `lightjob/` and `tests/` hold no comment or docstring.
- No quick fixes: no skipped tests, no special cases for tests, no TODOs. What cannot be done properly goes under `Deviations` in `notes.md`.

## Scope

```lightjob-scope
lightjob/**
tests/**
README.md
pyproject.toml
```

## Gate

```lightjob-gate
warm: true
python -m compileall -q lightjob tests
python -m unittest discover -s tests -v
```

## Deliver

- A directory with `patches/` (`git format-patch c4ce0c1..HEAD`), `notes.md` and `gate.log`.
- Hand it in with lightjob's `job_deliver`.
