# README: what lightjob is and how to start it, kept true by tests
Why: the repository is public but has no README, so nobody can tell what lightjob does or how to connect it to a client; and a README that lists tools and options drifts from the code unless a test holds it to it.

## Requirements
R1: A `README.md` at the root, at most 150 lines, in English, with these sections in this order: what lightjob is (2-4 sentences: a minimal MCP server that turns a written spec into a job a coding agent does in a clone, checked by a gate and a judge before it is paid and merged); the loop (post, brief, gate, deliver, judge, verdict, pay, merge, one line each); installing and connecting (Python 3.11+, standard library only, `pip install -e .` or `python -m lightjob`, the state directory rule `--dir`, then `LIGHTJOB_DIR`, then `~/.lightjob`, and one config example each for Claude Code, Gemini CLI and Antigravity, each a JSON `mcpServers` entry); a table of every tool with one line each; the spec format (title, `Why:`, `R<n>:` and `E<n>:` items, and a table of every fenced block); a table of every gate option; running the tests.
R2: `tests/test_readme.py` checks, reading the code rather than a list copied into the test: the README's tool table names exactly the tools `server.TOOLS` lists; its block table names exactly the blocks the spec parser and lint accept (the names `fenced_block` is called with under `lightjob/`); its gate-option table names exactly the options `parse_spec` accepts; each config example parses as JSON and starts lightjob with `-m lightjob` or the `lightjob` script.
R3: The test of R2 fails, naming what is missing or extra, when a tool, block or option is added to the code and not to the README, or the other way round; a test shows it for each of the three tables with a changed copy of the README.
R4: No other file changes.

```lightjob-context
lightjob/server.py:17-40
lightjob/judge.py#fenced_block
lightjob/judge.py#parse_spec
```

```lightjob-scope
README.md
tests/test_readme.py
```

```lightjob-gate
warm: true
fast: python -m unittest tests.test_readme -q
python -m compileall -q lightjob tests
python -m unittest discover -s tests -q
```
