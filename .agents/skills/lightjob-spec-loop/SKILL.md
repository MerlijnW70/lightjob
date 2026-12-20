---
name: lightjob-spec-loop
description: >-
  Turns a short or fuzzy user goal into a lint-clean, concrete lightjob spec and runs the full
  worker + independent judge + pay + merge loop with low token cost and no shortcuts. Use whenever
  the user wants to draft, post, or run a lightjob spec or fix/build something using lightjob.
---

# Lightjob Spec & Execution Loop

Use this 5-step procedure whenever building or fixing code through `lightjob` so human prompting
never leaks ambiguity into worker guesses.

## 1. Inspect the repo before drafting

- Read the target source files and search for all test files that import or assert on them.
- Identify any existing tests that pin behavior you plan to change (include them in `lightjob-scope`
  and name the allowed test change in `## Requirements`, or keep backwards compatibility).
- If splitting work across multiple parallel jobs, ensure their `lightjob-scope` file sets are
  completely disjoint.

## 2. Resolve real ambiguities (max 3–5 questions)

- If the user's request is short or underspecified, ask at most 3–5 crisp multiple-choice questions
  (with a recommended default) to lock down only genuine behavioral choices:
  - Error vs fallback semantics (e.g., raise `ValueError` vs default value)
  - Public API signature / backwards compatibility
  - Key edge cases (empty inputs, escaping, boundary values, concurrency)
  - Measurable speed/size constraints
- Skip asking if the user already provided exact requirements or asked you to decide and proceed.

## 3. Draft the spec with standing defaults

Write `docs/spec-<slug>.md` (UTF-8 without BOM) containing:

- `# <Title>` and `Why: <1–2 sentence rationale>`
- `## Requirements`: `R1`, `R2`, ... — concrete, observable, testable statements. Never use vague
  words (`properly`, `fast`, `good`, `reasonable`, `robust`, `simple`, `appropriate`).
- `## Edge cases`: `E1`, `E2`, ... — exact inputs and expected outputs/errors.
- ```` ```lightjob-context ````: every function/class being modified (`path#symbol` or `path:start-end`).
- ```` ```lightjob-scope ````: exact minimal file list.
- ```` ```lightjob-gate ```` standing defaults:
  - `warm: true`
  - `fast: <targeted unit test command>` (keeps worker iteration fast)
  - `mutants: 6` to `8` (Python) or `mutants: cargo` (Rust)
  - `mutants-budget: 60` to `180` (Python) or `600` (Rust)
  - `max-diff: 150` to `500` (prevents bloated diffs and keeps review/token cost low)
  - Full verification command(s) (e.g., compile check + full test suite)

## 4. Hard `job_lint` gate before `job_post`

1. Commit the spec file on the target branch.
2. Run `lightjob:job_lint` against the committed SHA.
3. Fix every `invalid`, `vague`, `ref`, `untested`, `pinned`, `enumeration`, `option`, and `size`
   warning, re-commit, and re-run `job_lint` until it returns `[]` (only ignore a warning if it is
   a verified false positive on a language builtin).
4. Call `lightjob:job_post` at the clean commit SHA.

## 5. Run separated Worker -> Judge -> Pay -> Merge

- **Worker** (isolated clone):
  1. Read `job_brief`.
  2. Implement cleanly: no quickfixes, no shortcuts, no comments, no docstrings, no TODOs, no
     skipped tests. Optimize for speed and low token cost.
  3. Write tests that kill any mutant on every added line.
  4. Iterate with `job_gate(full=false)`, commit in-scope files only, run `job_gate(full=true)`
     and verify `preflight` is absent and all commands exit `0`.
  5. Deliver via `job_deliver(clone=..., notes=...)` with `## Deviations` and only numbers backed
     by the gate output. If blocked by an out-of-scope test or spec conflict, file `job_question`
     instead of working around it.
- **Independent Judge** (separate agent):
  1. Call `job_judge(wait=110)` until the report completes.
  2. Inspect the full diff (`job_inspect(diff=true)`) and every open item (`job_inspect(item=...)`).
  3. Never rubber-stamp a killable surviving/uncovered mutant: record `job_verdict(pass=false)`
     with exact actionable feedback so the worker kills it in the next round. Only accept an open
     item if it is truly equivalent or unobservable.
  4. Record `job_verdict(pass=true)` only when all checks pass and every `R`/`E` item is satisfied.
- **Poster**:
  1. Answer any `job_question` (pinning a new spec version via `job_answer` if scope/requirements
     change).
  2. Once passed, call `job_pay`, then `job_merge`.
  3. Clean up clones/agents and run `job_prune` (or `python -m lightjob --prune`) when done.
