import json
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from lightjob import lint
from lightjob.jobs import Lightjob
from lightjob.judge import check_brief, parse_spec
from lightjob.server import TOOL_NAMES, tool_result
from lightjob.store import LightjobError
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import FENCE, GIT_ENV, ROOT, cached, git, load_tests

SPEC = "docs/spec.md"
GATE = ("python -m unittest discover -s tests -q", "cargo test")
NO_TEST = ("python -m compileall -q src",)


def lint_spec(requirements=("R1: answer() returns 42.",), gate=GATE, scope=("src/**",), extra=(), edges=()):
    lines = ["# Lint job", "", "## Requirements", "", *requirements, ""]
    if edges:
        lines += ["## Edge cases", "", *edges, ""]
    lines += [FENCE + "lightjob-scope", *scope, FENCE, "", FENCE + "lightjob-gate", *gate, FENCE, "", *extra]
    return "\n".join(lines) + "\n"


CLEAN = lint_spec()
FILES = {
    SPEC: CLEAN.encode(),
    "src/limits.py": b"MAX_DEPTH = 3\n",
    "src/tide_law.rs": b"pub fn tide() {}\n",
    "src/store.py": b"x = 1\n",
    "src/lib.rs": b"\n",
    "src/main.rs": b"\n",
    "src/mod.rs": b"\n",
    "src/__init__.py": b"\n",
    "server/tests/server.rs": b"use crate::tide_law;\n",
    "server/tests/other.rs": b"fn t() {}\n",
    "tests/test_store.py": b"import unittest\r\nimport store\r\n",
    "tests/test_plain.py": b"x = 2\n",
    "tests/test_init.py": b"import __init__, lib, main, mod\n",
    "tests/test_storehouse.py": b"storehouse = 1\n",
    "test_root.py": b"import store\n",
    "tests/test_café.py": b"assert MAX_DEPTH\n",
    "docs/notes.md": b"MAX_DEPTH WalkDir Many_Name\n",
    "tools/walk.py": b"WalkDir\r\ncrate::walk\r\nmax_depth my_file.txt Only_Big Only_Bin\r\n",
    "tools/big.txt": b"Only_Big " + b"x" * (1024 * 1024),
    "tools/edge.txt": b"Edge_Size " + b"y" * (1024 * 1024 - 10),
    "tools/blob.bin": b"\0Only_Bin",
    "tools/late.bin": b"z" * 8192 + b"\0Late_Nul",
    "my_file.txt": b"my_file.txt\n",
    **{f"tools/many/f{n}.py": b"Many_Name\n" for n in range(1, 8)},
}


def make_repo(folder, files):
    repo = folder / "repo"
    repo.mkdir(parents=True)
    git(["init", "--quiet"], repo)
    git(["config", "core.autocrlf", "false"], repo)
    for name, data in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    git(["add", "-A"], repo)
    git(["commit", "--quiet", "-m", "base"], repo)
    return repo, git(["rev-parse", "HEAD"], repo)


class CountingTree(lint.Tree):
    def __init__(self, repo, commit):
        super().__init__(repo, commit)
        self.reads = Counter()
        self.calls = 0

    def fetch(self, paths):
        self.reads.update(paths)
        self.calls += 1
        return super().fetch(paths)


class LintCase(unittest.TestCase):
    def setUp(self):
        self.repo, self.commit = cached(("lint", "rich"), lambda folder: make_repo(folder, FILES))[1]
        self.tree = CountingTree(self.repo, self.commit)
        self.addCleanup(self.tree.close)
        self.folder = Path(tempfile.mkdtemp())
        self.app = Lightjob(self.folder / "state")

    def run_lint(self, text, code=None):
        found = lint.warnings(self.tree, SPEC, text.encode("utf-8"))
        return [w for w in found if w["code"] == code or code is None and w["code"] != "uncommitted"]


class CleanTests(LintCase):
    def test_a_clean_spec_gives_an_empty_list(self):
        self.assertEqual(self.app.lint(SPEC, str(self.repo), self.commit), [])
        self.assertEqual(self.run_lint(CLEAN), [])
        self.assertEqual(self.tree.calls, 2)

    def test_lightjob_own_spec_has_no_untested_warning(self):
        found = self.app.lint("docs/spec-lint.md", str(ROOT), "HEAD")
        self.assertEqual([w for w in found if w["code"] == "untested"], [])

    def test_the_tool_answers_the_list(self):
        result = tool_result(self.app, {"name": "job_lint", "arguments": {
            "spec": SPEC, "repo": str(self.repo), "commit": self.commit}})
        self.assertFalse(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"]), [])
        self.assertEqual(TOOL_NAMES["job_lint"]["inputSchema"]["required"], ["spec", "repo", "commit"])

    def test_lint_refuses_what_is_not_spec_content(self):
        with self.assertRaisesRegex(LightjobError, "does not exist"):
            self.app.lint(SPEC, str(self.repo), "f" * 40)
        with self.assertRaisesRegex(LightjobError, "is not a file"):
            self.app.lint("docs/none.md", str(self.repo), self.commit)
        with self.assertRaisesRegex(LightjobError, "not a directory"):
            self.app.lint(SPEC, str(self.folder / "nowhere"), self.commit)
        with self.assertRaisesRegex(LightjobError, "cannot list commit"):
            lint.Tree(self.repo, "f" * 40)


class UncommittedTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.app = Lightjob(self.folder / "state")

    def test_a_spec_not_yet_committed_is_linted_on_disk(self):
        repo, commit = make_repo(self.folder, {"src/a.py": b"x = 1\n"})
        (repo / "docs").mkdir()
        (repo / "docs" / "spec.md").write_text(lint_spec(("R1: Make it good.",)), encoding="utf-8")
        found = self.app.lint(SPEC, str(repo), commit)
        self.assertEqual(found[0], {"code": "uncommitted", "line": 1, "text": SPEC,
                                    "hint": "commit the spec and lint that commit; these warnings are about the "
                                            "text on disk"})
        self.assertEqual([w["code"] for w in found], ["uncommitted", "vague"])

    def test_a_spec_changed_on_disk_is_uncommitted(self):
        repo, commit = make_repo(self.folder, {SPEC: CLEAN.encode(), "src/a.py": b"x = 1\n"})
        (repo / "docs" / "spec.md").write_text(CLEAN + "R9 is referred to.\n", encoding="utf-8")
        found = self.app.lint(SPEC, str(repo), commit)
        self.assertEqual([w["code"] for w in found], ["uncommitted", "ref"])

    def test_crlf_on_disk_matches_the_committed_text(self):
        repo, commit = make_repo(self.folder, {SPEC: CLEAN.encode(), "src/a.py": b"x = 1\n"})
        (repo / "docs" / "spec.md").write_bytes(CLEAN.replace("\n", "\r\n").encode())
        self.assertEqual(self.app.lint(SPEC, str(repo), commit), [])


class InvalidTests(LintCase):
    def test_a_missing_gate_is_invalid_at_line_one_and_skips_untested(self):
        text = "# x\n\n## Requirements\n\nR1: y.\n\n```lightjob-scope\ntests/**\n```\n"
        found = self.run_lint(text)
        message = "the spec has no ```lightjob-gate block; add one with one command per line"
        self.assertIn({"code": "invalid", "line": 1, "text": message,
                       "hint": "job_post refuses this spec until it is fixed"}, found)
        self.assertEqual([w for w in found if w["code"] == "untested"], [])

    def test_each_refusal_is_a_warning_with_its_message_in_order(self):
        text = lint_spec(("R1: one.", "R1: two."), gate=("timeout: x", "cargo test"))
        found = self.run_lint(text, "invalid")
        expected = []
        for check in (parse_spec, check_brief):
            with self.assertRaises(LightjobError) as caught:
                check(text)
            expected.append(str(caught.exception))
        self.assertEqual([(w["line"], w["text"]) for w in found], [(1, expected[1]), (13, expected[0])])

    def test_an_empty_evidence_block_points_at_its_fence(self):
        found = self.run_lint(lint_spec(extra=("```lightjob-evidence", "```")), "invalid")
        self.assertEqual([w["line"] for w in found], [16])

    def test_a_bad_context_line_points_at_itself(self):
        found = self.run_lint(lint_spec(extra=("```lightjob-context", "src/limits.py#NOPE", "```")), "invalid")
        self.assertEqual([w["line"] for w in found], [17])
        self.assertIn("NOPE", found[0]["text"])

    def test_check_spec_refuses_with_the_first_refusal(self):
        repo, commit = make_repo(self.folder, {SPEC: lint_spec(("R1: one.", "R1: two."),
                                                               gate=("timeout: x", "cargo test")).encode()})
        with self.assertRaisesRegex(LightjobError, "must give a positive number"):
            self.app.post(SPEC, str(repo), commit, 1, "x")

    def test_fault_line(self):
        rows = lint.spec_rows("a\n```lightjob-gate\n'q' \"d\"\n")
        self.assertEqual(lint.fault_line(rows, "line 'q' bad"), 3)
        self.assertEqual(lint.fault_line(rows, 'line "d" bad'), 3)
        self.assertEqual(lint.fault_line(rows, "line 'zz' in ```lightjob-gate"), 2)
        self.assertEqual(lint.fault_line(rows, "the ```lightjob-scope block"), 1)
        self.assertEqual(lint.fault_line(rows, "nothing"), 1)


class VagueTests(LintCase):
    def test_a_vague_requirement_is_warned(self):
        found = self.run_lint(lint_spec(("R1: The page loads Good and SMOOTH, very user-friendly.",)))
        self.assertEqual(found, [{"code": "vague", "line": 5,
                                  "text": "R1: The page loads Good and SMOOTH, very user-friendly.",
                                  "hint": "good, smooth, user-friendly cannot be checked; replace it with a number, "
                                          "an exact output or a command that decides it"}])

    def test_each_listed_word_is_vague(self):
        for word in lint.VAGUE_WORDS:
            with self.subTest(word=word):
                self.assertEqual(len(self.run_lint(lint_spec((f"R1: it is {word}.",)), "vague")), 1)

    def test_an_edge_case_spanning_lines_is_warned_at_its_first_line(self):
        found = self.run_lint(lint_spec(edges=("E1: Empty input", "stays robust.")))
        self.assertEqual([(w["code"], w["line"], w["text"]) for w in found], [("vague", 9, "E1: Empty input")])

    def test_no_warning_with_a_digit_in_backticks_or_part_of_a_word(self):
        for line in ("R1: robust within 3 s.", "R1: it stays `good`.", "R1: Goodness and nicety.",
                     "R1: robust `2`."):
            with self.subTest(line=line):
                self.assertEqual(self.run_lint(lint_spec((line,)), "vague"), [])

    def test_references_and_labels_do_not_count_as_digits(self):
        found = self.run_lint(lint_spec(("R1: fine.", "R2: as R1, but simple.")), "vague")
        self.assertEqual([w["line"] for w in found], [6])

    def test_a_third_level_heading_ends_the_section(self):
        text = lint_spec(extra=("### Requirements", "R5: good."))
        self.assertEqual(self.run_lint(text, "vague"), [])


class RefTests(LintCase):
    def test_an_undefined_reference_is_warned(self):
        found = self.run_lint(lint_spec(("R1: like R2 and E4, R2 again.",)), "ref")
        self.assertEqual(found, [{"code": "ref", "line": 5, "text": "R1: like R2 and E4, R2 again.",
                                  "hint": "the spec defines no R2, E4; define it under ## Requirements or "
                                          "## Edge cases, or correct the reference"}])

    def test_defined_and_fenced_references_are_not_warned(self):
        text = lint_spec(("R1: see E1.",), edges=("E1: see R1.",), extra=("```text", "R7", "```", "R1 E1"))
        self.assertEqual(self.run_lint(text, "ref"), [])


class OptionTests(LintCase):
    def test_an_option_without_a_colon_is_warned(self):
        gate = ("timeout 30", "mutants-budget 45", "warm=true", *GATE)
        found = self.run_lint(lint_spec(gate=gate), "option")
        self.assertEqual([(w["line"], w["text"]) for w in found],
                         [(12, "timeout 30"), (13, "mutants-budget 45"), (14, "warm=true")])
        self.assertEqual(found[1]["hint"], "this runs as a command; write `mutants-budget: 45` for the gate option")

    def test_options_with_a_colon_and_other_blocks_are_not_warned(self):
        text = lint_spec(gate=("timeout: 30", "fast: python -m unittest -q", *GATE),
                         extra=(FENCE + "text", "timeout 30", FENCE, "timeout 30"))
        self.assertEqual(self.run_lint(text, "option"), [])

    def test_a_command_starting_with_an_option_word_is_not_warned(self):
        self.assertEqual(self.run_lint(lint_spec(gate=("timeouts.sh", "fastlane test", *GATE)), "option"), [])


class UntestedTests(LintCase):
    def untested(self, gate):
        return [w["text"] for w in self.run_lint(lint_spec(gate=gate), "untested")]

    def test_blendo_case_a_law_test_missing_from_a_cargo_test_gate(self):
        found = self.run_lint(lint_spec(gate=("cargo test --test other", "python -m unittest discover -s tests")),
                              "untested")
        self.assertEqual(found, [{"code": "untested", "line": 11, "text": "server/tests/server.rs",
                                  "hint": "server/tests/server.rs names tide_law from the scope, but no gate "
                                          "command runs it; add a gate command that runs it, or say why it "
                                          "cannot break"}])
        self.assertEqual(self.untested(("cargo test --test server", "python -m unittest")), [])

    def test_a_gate_that_runs_no_test(self):
        self.assertEqual(self.untested(NO_TEST), ["server/tests/server.rs", "tests/test_store.py"])

    def test_fast_lines_are_not_gate_commands(self):
        self.assertEqual(self.untested(("fast: python -m unittest tests.test_store", *NO_TEST)),
                         ["server/tests/server.rs", "tests/test_store.py"])

    def test_commands_split_at_and_and_semicolon(self):
        self.assertEqual(self.untested(("cd . && cargo test --doc; python -m unittest tests.test_store",)),
                         ["server/tests/server.rs"])
        self.assertEqual(self.untested(("echo x && cargo test",)), ["tests/test_store.py"])

    def test_scope_matters(self):
        self.assertEqual([w["text"] for w in self.run_lint(lint_spec(gate=NO_TEST, scope=("lib/**",)), "untested")],
                         [])

    def test_subcommands(self):
        self.assertEqual(lint.subcommands("a 'b c' && d; e f; g"), [["a", "b c"], ["d"], ["e", "f"], ["g"]])
        self.assertEqual(lint.subcommands('x "open'), [["x", '"open']])
        self.assertEqual(lint.subcommands("&& ;"), [])

    def test_cargo_runs(self):
        cases = [("cargo test", True), ("cargo test --test server", True), ("cargo test --test other", False),
                 ("cargo test --test=server", True), ("cargo test --lib", False), ("cargo test --bins", False),
                 ("cargo test --doc", False), ("cargo test --lib --tests", True),
                 ("cargo test --doc --all-targets", True), ("cargo +nightly -q test server", True),
                 ("cargo test -- --test other", True), ("cargo build", False), ("cargo", False),
                 ("/usr/bin/cargo.exe test", True), ("python test", False), ("cargo test --test", True),
                 ("cargo test --test other --test server", True)]
        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(lint.cargo_runs(command.split(), "server"), expected)

    def test_unittest_runs(self):
        path = "tests/unit/test_store.py"
        cases = [("python -m unittest", True), ("python -m unittest -v -k x", True),
                 ("python -m unittest discover", True), ("python -m unittest discover -s tests", True),
                 ("python -m unittest discover -s ./tests/", True), ("python -m unittest discover -s tests/unit", True),
                 ("python -m unittest discover -s tests\\unit", True),
                 ("python -m unittest discover --start-directory=tests -q", True),
                 ("python -m unittest discover -s src", False), ("python -m unittest discover -s test", False),
                 ("python -m unittest discover -p x*.py", False), ("python -m unittest discover -p test_s*.py", True),
                 ("python -m unittest discover --pattern=x*.py", False),
                 ("python -m unittest discover tests test_*.py", True),
                 ("python -m unittest discover tests x*.py", False), ("python -m unittest discover lib", False),
                 ("python -m unittest discover -s", True),
                 ("python -m unittest tests.unit.test_store", True),
                 ("python -m unittest tests.unit.test_store.Case.test_x", True),
                 ("python -m unittest tests.unit.test_storex", False),
                 ("python -m unittest tests/unit/test_store.py", True),
                 ("python -m unittest -k x tests.other", False), ("python -m unittest -k tests.unit.test_store", True),
                 ("python -m pytest", False), ("python -c unittest", False), ("python -m", False)]
        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(lint.unittest_runs(command.split(), path), expected)

    def test_module_of(self):
        self.assertEqual(lint.module_of("./tests\\test_a.py"), "tests.test_a")
        self.assertEqual(lint.module_of("tests.test_a"), "tests.test_a")

    def test_is_test_file(self):
        cases = [("tests/test_a.py", True), ("a/tests/b/test_a.py", True), ("test_a.py", False),
                 ("tests/a_test.py", False), ("src/test_a.py", False), ("tests/test_a.pyc", False),
                 ("tests/a.rs", True), ("x/tests/a.rs", True), ("x/tests/y/a.rs", False), ("x/test/a.rs", False),
                 ("tests/test_a.rs", True)]
        for path, expected in cases:
            with self.subTest(path=path):
                self.assertEqual(lint.is_test_file(path), expected)

    def test_runs_takes_rust_files_to_cargo_and_python_files_to_unittest(self):
        self.assertTrue(lint.runs(["cargo test --test server"], "x/tests/server.rs"))
        self.assertFalse(lint.runs(["python -m unittest"], "x/tests/server.rs"))
        self.assertFalse(lint.runs(["cargo test"], "tests/test_a.py"))
        self.assertTrue(lint.runs(["true", "python -m unittest"], "tests/test_a.py"))


NAMES_GATE = ("python -m unittest discover -s tests -q", "cargo test", "node --test")
NAMES_FILES = {
    SPEC: lint_spec(gate=NAMES_GATE).encode(),
    "src/tools.py": b"def tool_alpha(): pass\ndef tool_beta(): pass\ndef tool_gamma(): pass\nwalk_more = WalkDir = 1\n",
    "src/view.js": b"import { sampleField } from './physics.js';\n",
    "tests/test_tools.py": (b"import unittest\n\n\nclass T(unittest.TestCase):\n"
                            b"    def test_list(self):\n"
                            b"        self.assertEqual(names(), [\"tool_alpha\", \"tool_beta\",\n"
                            b"                                   \"tool_gamma\"])\n\n"
                            b"    def test_pins(self):\n        self.assertEqual(tool_alpha() + tool_beta(), 2)\n\n"
                            b"    def test_calls(self):\n        tool_delta()\n        self.assertTrue(WalkDir)\n\n"
                            b"    def test_dict(self):\n        self.assertEqual(walk_more(), {\"a\": 1})\n\n\n"
                            b"def helper():\n    self.assertEqual(walk_less(), 1)\n"),
    "tests/test_named.py": b"def test_x(self):\n    self.assertEqual(named_only(), 1)\n",
    "tests/test_unrun.py": b"def test_x(self):\n    self.assertEqual(unrun_name(), 1)\n",
    "server/tests/law.rs": (b"#[test]\nfn pins() {\n    assert_eq!(rust_law(), vec![1, 2]);\n}\n\n"
                            b"#[test]\nfn calls() {\n    rust_call();\n    assert!(true);\n}\n"),
    "test/orbit.test.js": (b"test('orbit', () => {\n  expect(predictOrbit(1)).toEqual([1, 2]);\n});\n"
                           b"it('field', () => {\n  sampleField(2);\n});\n"),
    "tools/listing.txt": b"rust_law rust_call named_only unrun_name walk_less tool_delta predictOrbit\n",
}


class NamesCase(LintCase):
    def setUp(self):
        super().setUp()
        self.repo, self.commit = cached(("lint", "names"), lambda folder: make_repo(folder, NAMES_FILES))[1]
        self.tree = CountingTree(self.repo, self.commit)
        self.addCleanup(self.tree.close)

    def codes(self, *lines, code, scope=("src/**",), requirements=("R1: answer() returns 42.",), gate=NAMES_GATE):
        text = lint_spec(requirements, gate=gate, scope=scope, extra=lines)
        return [(w["text"], w["files"]) for w in self.run_lint(text, code)]


class PinnedTests(NamesCase):
    def test_a_name_compared_to_a_literal_in_a_test_is_pinned(self):
        found = self.run_lint(lint_spec(gate=NAMES_GATE, extra=("Change `tool_alpha`.",)), "pinned")
        self.assertEqual(found, [{"code": "pinned", "line": 17, "text": "tool_alpha",
                                  "hint": "tool_alpha is compared to a literal in a test the gate runs; add it to the "
                                          "scope", "files": ["tests/test_tools.py"]}])

    def test_inside_the_scope_the_hint_asks_for_the_requirements(self):
        found = self.run_lint(lint_spec(gate=NAMES_GATE, scope=("src/**", "tests/test_tools.py"),
                                        extra=("`walk_more`",)), "pinned")
        self.assertEqual([w["hint"] for w in found],
                         ["walk_more is compared to a literal in a test the gate runs; allow that test to change in "
                          "the requirements"])

    def test_the_hint_follows_the_scope_of_the_file(self):
        found = self.run_lint(lint_spec(gate=NAMES_GATE, scope=("src/**", "server/**"),
                                        extra=("`rust_law`", "`tool_beta`")), "pinned")
        self.assertEqual([(w["text"], w["hint"][-21:]) for w in found],
                         [("rust_law", "e in the requirements"), ("tool_beta", "; add it to the scope")])

    def test_each_language_pins(self):
        self.assertEqual(self.codes("`rust_law` `predictOrbit` `walk_more`", code="pinned"),
                         [("rust_law", ["server/tests/law.rs"]), ("predictOrbit", ["test/orbit.test.js"]),
                          ("walk_more", ["tests/test_tools.py"])])

    def test_a_name_only_inside_a_string_literal_is_not_pinned(self):
        self.assertEqual(self.codes("`tool_gamma`", code="pinned"), [])

    def test_calls_without_a_literal_assertion_are_not_pinned(self):
        self.assertEqual(self.codes("`rust_call` `sampleField` `tool_delta` `walk_less` `WalkDir`", code="pinned"),
                         [])

    def test_tests_the_gate_does_not_run_or_the_requirements_name_are_not_pinned(self):
        self.assertEqual(self.codes("`unrun_name`", code="pinned", gate=("python -m unittest discover -s tests",)),
                         [("unrun_name", ["tests/test_unrun.py"])])
        self.assertEqual(self.codes("`unrun_name`", code="pinned", gate=("python -m unittest tests.test_tools",)), [])
        self.assertEqual(self.codes("`named_only`", code="pinned"), [("named_only", ["tests/test_named.py"])])
        self.assertEqual(self.codes("`named_only`", code="pinned",
                                    requirements=("R1: tests/test_named.py may change.",)), [])

    def test_a_context_name_is_read_and_never_pinned(self):
        context = ("```lightjob-context", "src/tools.py#tool_alpha", "```", "`tool_alpha` `tool_beta`")
        self.assertEqual(self.codes(*context, code="pinned"), [("tool_beta", ["tests/test_tools.py"])])

    def test_a_fenced_name_or_an_invalid_gate_gives_nothing(self):
        self.assertEqual(self.codes("```text", "`tool_alpha`", "```", code="pinned"), [])
        self.assertEqual(self.codes("`tool_alpha`", code="pinned", gate=("timeout: x", "node --test")), [])

    def test_context_names(self):
        text = lint_spec(extra=("```lightjob-context", "a/b.py#Lightjob.post", "a/c.rs#grit::step", "a/d.py:1-3",
                                "a/e.py#plain", "```"))
        self.assertEqual(lint.context_names(text), {"Lightjob.post", "post", "grit::step", "step", "plain"})
        self.assertEqual(lint.context_names("no block"), set())


class EnumerationTests(NamesCase):
    def test_a_new_name_beside_a_listing_is_warned(self):
        found = self.run_lint(lint_spec(gate=NAMES_GATE, extra=("Add `tool_omega`.",)), "enumeration")
        self.assertEqual(found, [{"code": "enumeration", "line": 17, "text": "tool_omega",
                                  "hint": "tool_omega is new, and a test lists the tool_ names one by one; add it to "
                                          "the scope", "files": ["tests/test_tools.py"]}])
        found = self.run_lint(lint_spec(gate=NAMES_GATE, scope=("tests/**",), extra=("`tool_omega`",)),
                              "enumeration")
        self.assertTrue(found[0]["hint"].endswith("; allow that test to change in the requirements"))

    def test_existing_names_short_prefixes_and_small_listings_are_not_warned(self):
        for line in ("`tool_beta`", "`too_new`", "`toolNew`", "`walk_new`", "`rust_new`"):
            with self.subTest(line=line):
                self.assertEqual(self.codes(line, code="enumeration"), [])

    def test_a_name_only_in_docs_or_the_spec_is_new(self):
        repo, commit = make_repo(self.folder, {"docs/other.md": b"tool_omega\n", "a/tests/test_t.py":
                                               b"x = (tool_a,\n     tool_b, tool_c)\ny = [tool_a, tool_b,\n tool_c]\n"})
        tree = lint.Tree(repo, commit)
        self.addCleanup(tree.close)
        found = lint.warnings(tree, SPEC, lint_spec(extra=("`tool_omega`",)).encode())
        self.assertEqual([(w["code"], w["files"]) for w in found if w["code"] == "enumeration"],
                         [("enumeration", ["a/tests/test_t.py"])])

    def test_the_spec_file_itself_does_not_make_a_name_known(self):
        text = lint_spec(extra=("`tool_omega`",))
        repo, commit = make_repo(self.folder, {"notes/spec.md": text.encode(),
                                               "tests/test_t.py": b"tool_a, tool_b, tool_c\n"})
        tree = lint.Tree(repo, commit)
        self.addCleanup(tree.close)
        found = lint.warnings(tree, "notes/spec.md", text.encode())
        self.assertEqual([w["files"] for w in found if w["code"] == "enumeration"], [["tests/test_t.py"]])

    def test_names_must_be_distinct_and_the_prefix_three_characters(self):
        repo, commit = make_repo(self.folder, {"tests/test_t.py": b"tool_a tool_a tool_b\nto_a to_b to_c\n"
                                                                  b"abc_a abc_b abc_c\n"})
        tree = lint.Tree(repo, commit)
        self.addCleanup(tree.close)
        found = lint.warnings(tree, SPEC, lint_spec(extra=("`tool_omega` `to_omega` `abc_omega`",)).encode())
        self.assertEqual([w["text"] for w in found if w["code"] == "enumeration"], ["abc_omega"])

    def test_a_test_named_in_the_requirements_is_not_warned(self):
        self.assertEqual(self.codes("`tool_omega`", code="enumeration",
                                    requirements=("R1: tests/test_tools.py lists it.",)), [])

    def test_bracket_groups(self):
        self.assertEqual(lint.bracket_groups("a[b[c]d]]e["), [(3, 6), (1, 8)])

    def test_listing_groups(self):
        self.assertEqual(lint.listing_groups("a = ['[x', y]\nz", "t.py"), ["a = ['[x', y]", "z", "['[x', y]"])


class NameTests(LintCase):
    def test_is_name(self):
        cases = [("a::b", True), ("aBcd", True), ("sampleField", True), ("WalkDir", True), ("a_bc", True),
                 ("job_close", True), ("x_1y", True), ("aBc", False), ("Error", False), ("HEAD", False),
                 ("JSON", False), ("README.md", False), ("_abc", False), ("abc_", False), ("a__b", False),
                 ("ABcd", False), ("x/y_z", False), ("a_b c", False), ("walkdir", False), ("WALK", False),
                 ("1_23", True)]
        for name, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(lint.is_name(name, set()), expected)
        self.assertFalse(lint.is_name("a_bc", {"a_bc"}))

    def test_spec_names_keep_the_first_line_and_skip_file_names(self):
        rows = lint.spec_rows("`job_a` `my_file.txt`\n```\n`job_b`\n```\n`job_c` `job_a`")
        self.assertEqual(lint.spec_names(self.tree, rows), {"job_a": 1, "job_c": 5})

    def test_a_spec_naming_error_gives_nothing(self):
        self.assertEqual(self.run_lint(lint_spec(("R1: throw `Error` with `HEAD` and `JSON`.",))), [])


class ScanTests(unittest.TestCase):
    def test_mask_blanks_strings_and_comments(self):
        self.assertEqual(lint.mask("a = \"x#y\" # c\nb = '''q\nr''' + \"open\nz", "py"),
                         "a = \"sss\"    \nb = '''s\ns''' + \"ssss\nz")
        self.assertEqual(lint.mask("f<'a>(x: &'a str) { c = '}'; \"s\\\"t\" } // }", "rs"),
                         "f<'a>(x: &'a str) { c = 's'; \"ssss\" }     ")
        self.assertEqual(lint.mask("x = `a\nb` // y\n'#'", "js"), "x = `s\ns`     \n's'")
        self.assertEqual(lint.mask("'''ab", "py"), "'''ss")
        self.assertEqual(lint.mask("\"a\\", "py"), "\"ss")
        self.assertEqual(lint.mask("#", "py"), " ")

    def test_string_end(self):
        self.assertEqual(lint.string_end("ab'c", 0, "'"), 2)
        self.assertEqual(lint.string_end("a\\'b'", 0, "'"), 4)
        self.assertEqual(lint.string_end("ab\ncd", 0, "\""), 2)
        self.assertEqual(lint.string_end("ab\ncd`", 0, "`"), 5)
        self.assertEqual(lint.string_end("ab\nc'''", 0, "'''"), 4)
        self.assertEqual(lint.string_end("ab\\", 0, "'"), 3)

    def test_closing_and_split_args(self):
        self.assertEqual(lint.closing("f(a, [b), c]) d", 1), 11)
        self.assertEqual(lint.closing("(()", 0), 2)
        self.assertEqual(lint.split_args("a, f(b, c), {d: 1, e: 2}, [g, h]"), ["a", " f(b, c)", " {d: 1, e: 2}",
                                                                                 " [g, h]"])
        self.assertEqual(lint.split_args(""), [""])

    def test_is_literal(self):
        cases = [("[1, 2]", True), (" {'a': 1} ", True), ("(1, 2)", True), ("(1)", False), ("(1,)", True),
                 ("'sss'", True), ("b\"ss\"", True), ("'''s'''", True), ("`s`", True), ("&\"s\"", True),
                 ("vec![1]", True), ("&[1]", True), ("42", True), ("-3.5", True), (".5e3", True), ("1u32", True),
                 ("1_000", True), ("x", False), ("[1] + y", False), ("'s' + y", False), ("", False),
                 ("f(1)", False), ("{a}.b", False), ("x1", False), ("- 1", False)]
        for arg, expected in cases:
            with self.subTest(arg=arg):
                self.assertEqual(lint.is_literal(arg), expected)

    def test_asserts_literal(self):
        cases = [("self.assertEqual(x, [1])", True), ("assertEqual(x, y)", False), ("assert_eq!(a, 1)", True),
                 ("assert.equal(a, 's')", True), ("assert.deepEqual(a, {})", True), ("assert.strictEqual(a, 2)", True),
                 ("expect(f(1)).toEqual([1, 2])", True), ("expect(x).toBe(3)", True), ("expect(x).toBe(y)", False),
                 ("expect(3).toBeTruthy()", False), ("myassertEqual(x, 1)", False), ("assert.ok(1)", False),
                 ("assert_eq!(a, b); assert_eq!(c, 2)", True), ("assertTrue(1)", False), ("toEqual(1)", False)]
        for body, expected in cases:
            with self.subTest(body=body):
                self.assertEqual(lint.asserts_literal(body), expected)

    def test_test_spans(self):
        python = "def test_a():\n    x\n\n    y\nz\n    def test_b(self):\n        q\n    w\nasync def test_c(): r"
        self.assertEqual([python[a:b] for a, b in lint.test_spans(python, "py")],
                         ["def test_a():\n    x\n\n    y", "    def test_b(self):\n        q",
                          "async def test_c(): r"])
        tabbed = "\tdef test_t():\n\t\tx\n\ty"
        self.assertEqual([tabbed[a:b] for a, b in lint.test_spans(tabbed, "py")], ["\tdef test_t():\n\t\tx"])
        rust = "#[test]\nfn a() { b { c } }\nfn d() {}\n#[test]"
        self.assertEqual([rust[a:b] for a, b in lint.test_spans(rust, "rs")],
                         ["#[test]\nfn a() { b { c } }", "#[test]"])
        script = "test('a', () => { f(1) }); x.test(2); it ('b', g); fit(3)"
        self.assertEqual([script[a:b] for a, b in lint.test_spans(script, "js")],
                         ["test('a', () => { f(1) })", "it ('b', g)"])

    def test_pinning_bodies(self):
        text = "def test_a():\n    assertEqual(x, 's)')\ndef test_b():\n    assertEqual(x, y)\n"
        self.assertEqual(lint.pinning_bodies(text, "tests/test_x.py"), ["def test_a():\n    assertEqual(x, 'ss')"])

    def test_code_warnings_cap_files_at_five(self):
        scope = [lint.judge.glob_regex("in/**")]
        files = [f"out/{n}" for n in range(7)] + ["in/a"]
        found = lint.code_warnings("pinned", "n_m", 3, files, scope, "h")
        self.assertEqual(found, [{"code": "pinned", "line": 3, "text": "n_m", "hint": "h; add it to the scope",
                                  "files": files[:5]},
                                 {"code": "pinned", "line": 3, "text": "n_m",
                                  "hint": "h; allow that test to change in the requirements", "files": ["in/a"]}])
        self.assertEqual(lint.code_warnings("pinned", "n_m", 3, [], scope, "h"), [])

    def test_named_in_items(self):
        items = [{"text": "see tests/test_a.py"}]
        self.assertTrue(lint.named_in_items(items, "tests/test_a.py"))
        self.assertFalse(lint.named_in_items(items, "test_a.py"))
        self.assertFalse(lint.named_in_items(items, "tests/test_a.p"))


FIXTURES = ROOT / "tests" / "fixtures" / "lint"
CASES = {"48660bc": "docs/spec-warm-cleanup.md", "3131f89": "docs/spec-question.md", "9102333": "docs/spec-lint.md",
         "7411ef5": "docs/spec-stable-suite.md", "7a78a3b": "docs/spec-readme.md", "ad113ef": "docs/spec-inspect.md"}
PHYSICS = {
    "src/physics.js": b"export function sampleField(x) { return x; }\nexport function predictOrbit(t) { return [t]; }\n",
    "src/view.js": b"import { sampleField, predictOrbit } from './physics.js';\n",
    "test/physics.test.js": (b"import { test } from 'node:test';\nimport assert from 'node:assert';\n"
                             b"import { sampleField, predictOrbit } from '../src/physics.js';\n\n"
                             b"test('orbit', () => {\n  predictOrbit(1);\n  assert.ok(sampleField(2));\n});\n"),
}
PINNING = b"\ntest('pinned', () => {\n  expect(predictOrbit(1)).toEqual([1, 2]);\n});\n"


def fixture_files(case):
    folder = FIXTURES / case
    return {path.relative_to(folder).as_posix().removesuffix(".fixture"): path.read_bytes()
            for path in folder.rglob("*.fixture")}


class ReplayTests(unittest.TestCase):
    def replay(self, files, rel):
        repo, commit = make_repo(Path(tempfile.mkdtemp()), files)
        found = lint.lint(str(repo), commit, rel, files[rel])
        return [(w["code"], w["text"], w["files"]) for w in found if w["code"] in ("pinned", "enumeration")]

    def lightjob_case(self, case):
        return self.replay(fixture_files(case), CASES[case])

    def test_jobs_51_and_53_enumerate_the_new_tools(self):
        self.assertEqual(self.lightjob_case("3131f89"),
                         [("enumeration", "job_question", ["tests/test_lightjob.py"]),
                          ("enumeration", "job_answer", ["tests/test_lightjob.py"])])
        self.assertEqual(self.lightjob_case("9102333"),
                         [("enumeration", "job_lint", ["tests/test_lightjob.py"])])

    def test_other_specs_give_neither_code(self):
        for case in ("48660bc", "7411ef5", "7a78a3b", "ad113ef"):
            with self.subTest(case=case):
                self.assertEqual(self.lightjob_case(case), [])

    def test_a_javascript_builtin_gives_nothing(self):
        spec = lint_spec(("R1: throw `Error` when the orbit is empty.",), gate=("node --test",), scope=("src/view.js",))
        self.assertEqual(self.replay({**PHYSICS, SPEC: spec.encode()}, SPEC), [])

    def test_imported_names_are_pinned_only_by_a_literal_assertion(self):
        spec = lint_spec(("R1: the view draws `sampleField` and `predictOrbit` from `src/physics.js`.",),
                         gate=("node --test",), scope=("src/view.js",)).encode()
        self.assertEqual(self.replay({**PHYSICS, SPEC: spec}, SPEC), [])
        pinned = {**PHYSICS, SPEC: spec, "test/physics.test.js": PHYSICS["test/physics.test.js"] + PINNING}
        self.assertEqual(self.replay(pinned, SPEC), [("pinned", "predictOrbit", ["test/physics.test.js"])])


class TreeTests(LintCase):
    def test_big_and_binary_blobs_are_skipped(self):
        repo, commit = make_repo(self.folder, {
            "tests/test_t.py": b"x = [Only_Big, Only_Bin, Only_Edge]\n", "a/big.txt": b"Only_Big " + b"x" * (1024 * 1024),
            "a/edge.txt": b"Only_Edge " + b"y" * (1024 * 1024 - 10), "a/blob.bin": b"\0Only_Bin"})
        tree = CountingTree(repo, commit)
        self.addCleanup(tree.close)
        found = lint.warnings(tree, SPEC, lint_spec(extra=("`Only_New`",)).encode())
        self.assertEqual([w["files"] for w in found if w["code"] == "enumeration"], [["tests/test_t.py"]])
        self.assertNotIn("a/big.txt", tree.reads)
        self.assertIn("a/blob.bin", tree.reads)

    def test_each_blob_is_read_at_most_once_and_big_blobs_never(self):
        self.run_lint(lint_spec(gate=NO_TEST, extra=("`MAX_DEPTH`", "`WalkDir`")))
        self.run_lint(lint_spec(gate=NO_TEST, extra=("`Many_Name`",)))
        self.assertEqual(max(self.tree.reads.values()), 1)
        self.assertNotIn("tools/big.txt", self.tree.reads)
        self.assertIn("tools/edge.txt", self.tree.reads)
        self.assertIn("tools/blob.bin", self.tree.reads)
        self.assertIn("tests/test_store.py", self.tree.reads)
        self.assertEqual(self.tree.calls, 3)
        self.assertEqual(self.tree.read(["tools/blob.bin", "tools/big.txt", "missing.txt"]), {})

    def test_a_crlf_blob_reads_as_lines(self):
        self.assertEqual(self.tree.read(["tests/test_store.py"]),
                         {"tests/test_store.py": "import unittest\nimport store\n"})

    def test_a_missing_object_reads_as_nothing(self):
        self.tree.sizes["gone.txt"] = 3
        self.tree.sizes["bad\nname"] = 3
        self.assertEqual(self.tree.read(["gone.txt", "bad\nname", "src/store.py"]), {"src/store.py": "x = 1\n"})
        self.assertEqual(sorted(self.tree.reads), ["gone.txt", "src/store.py"])


class JavaScriptTests(unittest.TestCase):
    def test_is_test_file(self):
        cases = [("src/a.test.js", True), ("a.spec.js", True), ("test/a.js", True), ("x/tests/y/a.js", True),
                 ("src/a.js", False), ("test/a.ts", False), ("src/test.js", False), ("tests/a.json", False)]
        for path, expected in cases:
            with self.subTest(path=path):
                self.assertEqual(lint.is_test_file(path), expected)

    def test_node_runs(self):
        path = "test/unit/a.test.js"
        cases = [("node --test", True), ("node --test test", True), ("node --test ./test/", True),
                 ("node --test test\\unit", True), ("node --test test/unit/a.test.js", True),
                 ("node --test test/*/*.test.js", True), ("node --test src", False), ("node test/unit/a.test.js", False),
                 ("node --test tes", False), ("/usr/bin/node.exe --test", True), ("npm test", True), ("npm t", True),
                 ("npm --silent test", True), ("npm run test", True), ("npm run build", False), ("npm install", False),
                 ("npm", False), ("python -m unittest", False)]
        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(lint.node_runs(command.split(), path), expected)

    def test_runs_takes_javascript_files_to_node_only(self):
        self.assertTrue(lint.runs(["true", "npm test"], "test/a.js"))
        self.assertFalse(lint.runs(["python -m unittest discover -p *.js"], "test/a.js"))
        self.assertFalse(lint.runs(["node --test"], "tests/test_a.py"))
        self.assertFalse(lint.runs(["node --test"], "x/tests/a.rs"))

    def test_untested_counts_javascript_tests(self):
        repo, commit = make_repo(Path(tempfile.mkdtemp()), {"src/orbit.js": b"\n", "test/orbit.test.js": b"orbit\n"})
        tree = lint.Tree(repo, commit)
        self.addCleanup(tree.close)
        found = lint.warnings(tree, SPEC, lint_spec(gate=NO_TEST).encode())
        self.assertEqual([w["text"] for w in found if w["code"] == "untested"], ["test/orbit.test.js"])
        found = lint.warnings(tree, SPEC, lint_spec(gate=("npm test",)).encode())
        self.assertEqual([w["text"] for w in found if w["code"] == "untested"], [])


class SpecRowsTests(unittest.TestCase):
    def test_fences_and_lines_are_marked(self):
        self.assertEqual(lint.spec_rows("a\n```x\nb\n```\nc"),
                         [(1, "a", False), (2, "```x", True), (3, "b", True), (4, "```", True), (5, "c", False)])


COUNTED_LINT = """import json, sys
from lightjob.jobs import Lightjob
programs = []
sys.addaudithook(lambda event, args: programs.append(args[0]) if event == "subprocess.Popen" else None)
found = Lightjob(sys.argv[1]).lint(*sys.argv[2:])
print(json.dumps([len(programs), [w["files"] for w in found]]))
"""


class LargeRepoTests(unittest.TestCase):
    def test_five_thousand_files_lint_with_few_programs(self):
        folder = Path(tempfile.mkdtemp())
        repo = folder / "repo"
        repo.mkdir()
        git(["init", "--quiet"], repo)
        spec = lint_spec(extra=("`Wide_New`",)).encode()
        stream = [b"blob\nmark :1\ndata %d\n%s\n" % (len(spec), spec)]
        for n in range(5000):
            data = b"value %d Wide_Name\n" % n if n == 4321 else b"value %d\n" % n
            stream.append(b"blob\nmark :%d\ndata %d\n%s\n" % (n + 2, len(data), data))
        stream.append(b"commit refs/heads/main\ncommitter T <t@example.invalid> 0 +0000\ndata 4\nbase\n")
        stream.append(b"M 100644 :1 docs/spec.md\n")
        stream.append(b"M 100644 inline tests/test_wide.py\ndata 36\nnames = [Wide_Name, Wide_A, Wide_B]\n")
        stream += [b"M 100644 :%d data/f%d.txt\n" % (n + 2, n) for n in range(5000)]
        subprocess.run(["git", "fast-import", "--quiet"], cwd=repo, input=b"".join(stream), env=GIT_ENV,
                       check=True, capture_output=True)
        (repo / "docs").mkdir()
        (repo / "docs" / "spec.md").write_bytes(spec)
        done = subprocess.run([sys.executable, "-c", COUNTED_LINT, str(folder / "state"), SPEC, str(repo),
                               "refs/heads/main"], cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        programs, files = json.loads(done.stdout)
        self.assertIn(programs, range(1, 11))
        self.assertEqual(files, [["tests/test_wide.py"]])


class PostWarningTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.app = Lightjob(self.folder / "state")
        self.repo, self.commit = make_repo(self.folder, {SPEC: lint_spec(("R1: Make it nice.",)).encode()})

    def test_post_returns_warnings_and_does_not_store_them(self):
        posted = self.app.post(SPEC, str(self.repo), self.commit, 1, "x")
        self.assertEqual([w["code"] for w in posted["warnings"]], ["vague"])
        stored = json.dumps(self.app.store.load_job(posted["id"]))
        self.assertNotIn("warnings", stored)

    def test_answer_returns_warnings_only_when_it_pins_a_version(self):
        job = self.app.post(SPEC, str(self.repo), self.commit, 1, "x")["id"]
        self.app.question(job, "Which?")
        self.app.question(job, "And?")
        self.assertNotIn("warnings", self.app.answer(job, "q1", "That."))
        (self.repo / "docs" / "spec.md").write_text(lint_spec(("R1: Make it 3 and see R4.",)), encoding="utf-8")
        git(["commit", "--quiet", "-am", "v2"], self.repo)
        answered = self.app.answer(job, "q2", "This.", SPEC, "HEAD")
        self.assertEqual([w["code"] for w in answered["warnings"]], ["ref"])
        self.assertNotIn("warnings", json.dumps(self.app.store.load_job(job)))


RUST_CONTEXT_FILE = (
    b"pub enum TileKind {\n"
    b"    AshlarStone = 1,\n"
    b"    Mortar,\n"
    b"    Liquid(u8),\n"
    b"    Door {\n"
    b"        is_open: bool,\n"
    b"    },\n"
    b"}\n\n"
    b"pub struct InputState {\n"
    b"    pub torch_toggle: bool,\n"
    b"    pub(crate) move_speed: f32,\n"
    b"    raw_code: u32,\n"
    b"}\n\n"
    b"pub struct MaterialId(pub u8);\n\n"
    b"impl MaterialId {\n"
    b"    pub const ASHLAR_STONE: u8 = 1;\n"
    b"    pub fn new(raw: u8) -> Self {\n"
    b"        sibling_helper(raw);\n"
    b"        Self(raw)\n"
    b"    }\n"
    b"}\n\n"
    b"pub struct Boxed<T> {\n"
    b"    pub inner_val: T,\n"
    b"}\n\n"
    b"impl<T> Boxed<T> {\n"
    b"    pub const MAX_CAP: usize = 4;\n"
    b"}\n\n"
    b"// impl MaterialId {\n"
    b"//     pub const FAKE_CONST: u8 = 9;\n"
    b"// }\n\n"
    b"pub fn context_fn(x: u8) -> u8 {\n"
    b"    sibling_helper(x)\n"
    b"}\n\n"
    b"pub fn sibling_helper(x: u8) -> u8 {\n"
    b"    x\n"
    b"}\n"
)
RUST_CONTEXT_TEST = (
    b"#[test]\nfn pins_all() {\n"
    b"    assert_eq!(MaterialId::ASHLAR_STONE, 1);\n"
    b"    assert_eq!(MaterialId::new(1), MaterialId(1));\n"
    b"    assert_eq!(input.torch_toggle, true);\n"
    b"    assert_eq!(TileKind::AshlarStone, 1);\n"
    b"    assert_eq!(Boxed::MAX_CAP, 4);\n"
    b"    assert_eq!(context_fn(1), 1);\n"
    b"    assert_eq!(sibling_helper(1), 1);\n"
    b"}\n"
)


class ReadOnlyContextTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def test_declared_names_python(self):
        snippet = (
            "def first_fn():\n"
            "    local_var = 1\n"
            "    sibling_call()\n"
            "async def second_fn():\n"
            "    inner = 2\n"
            "TOP_CONST = 10\n"
            "CHAIN_A = CHAIN_B = 20\n"
            "x == 1\n"
            "# def commented_fn():\n"
            "class MyClass:\n"
            "    CLASS_VAL = 3\n"
            "    def method_one(self):\n"
            "        local_in_method = 4\n"
            "    AFTER_METHOD = 5\n"
        )
        found = lint.declared_names(snippet, "src/mod.py")
        self.assertEqual(found, {"first_fn", "second_fn", "TOP_CONST", "CHAIN_A", "CHAIN_B",
                                 "MyClass", "CLASS_VAL", "method_one", "AFTER_METHOD"})

    def test_declared_names_brace_languages(self):
        rust_snippet = (
            "pub fn alpha_fn() -> u32 {\n"
            "    let local_x = beta_call();\n"
            "    FakeLit { fake_field: 1 };\n"
            "    local_x\n"
            "}\n"
            "pub const fn gamma_fn() -> u32 { 1 }\n"
            "pub struct InputState {\n"
            "    pub torch_toggle: bool,\n"
            "    raw_code: u32,\n"
            "}\n"
            "pub enum TileKind {\n"
            "    AshlarStone = 1,\n"
            "    Mortar,\n"
            "    Liquid(u8),\n"
            "    Door {\n"
            "        is_open: bool,\n"
            "    },\n"
            "}\n"
            "pub const MAX_TILES: usize = 8;\n"
            "pub static GLOBAL_FLAG: bool = false;\n"
            "pub static mut MUT_COUNT: usize = 0;\n"
            "pub trait Drawable {\n"
            "    fn draw_tile(&self);\n"
            "}\n"
            "pub type TileIndex = u16;\n"
            "// pub fn ignored_fn() {}\n"
        )
        self.assertEqual(lint.declared_names(rust_snippet, "src/tile.rs"), {
            "alpha_fn", "gamma_fn", "InputState", "torch_toggle", "raw_code", "TileKind",
            "AshlarStone", "Mortar", "Liquid", "Door", "is_open", "MAX_TILES", "GLOBAL_FLAG",
            "MUT_COUNT", "Drawable", "draw_tile", "TileIndex",
        })
        js_snippet = (
            "export class OrbitView {\n"
            "}\n"
            "export const MAX_ORBITS = 3;\n"
            "export async function sampleField(x) {\n"
            "  return helperCall(x);\n"
            "}\n"
            "export type OrbitId = number;\n"
        )
        self.assertEqual(lint.declared_names(js_snippet, "src/view.ts"),
                         {"OrbitView", "MAX_ORBITS", "sampleField", "OrbitId"})

    def test_is_read(self):
        self.assertIs(lint.is_read("MaterialId::ASHLAR_STONE", {"MaterialId"}), True)
        self.assertIs(lint.is_read("input.torch_toggle", {"torch_toggle"}), True)
        self.assertIs(lint.is_read("tool_beta", {"tool_alpha"}), False)
        self.assertIs(lint.is_read("foo(1)", {"foo(1)"}), True)
        self.assertIs(lint.is_read("foo(1)", {"foo"}), True)
        self.assertIs(lint.is_read("foo[0]", {"foo"}), True)
        self.assertIs(lint.is_read("Type::new(arg)", {"Type"}), True)
        self.assertIs(lint.is_read("Type::new(arg)", {"new"}), True)
        self.assertIs(lint.is_read("a::b::c", {"a"}), True)
        self.assertIs(lint.is_read("a::b::c", {"c"}), True)
        self.assertIs(lint.is_read("a::b::c", {"b"}), False)
        self.assertIs(lint.is_read("a.b.c", {"c"}), True)
        self.assertIs(lint.is_read("a.b.c", {"a"}), False)
        self.assertIs(lint.is_read("a.b.c", {"b"}), False)
        self.assertIs(lint.is_read("obj.field[0]", {"field"}), True)

    def test_context_read_names_zero_reads_without_context_and_batches_reads(self):
        repo, commit = make_repo(self.folder, {
            "src/a.py": b"def alpha_fn():\n    beta_fn()\nCONST_A = 1\nCONST_B = 2\n",
            "src/mat.rs": RUST_CONTEXT_FILE,
        })
        tree = CountingTree(repo, commit)
        self.addCleanup(tree.close)
        self.assertEqual(lint.context_read_names(tree, lint_spec()), set())
        self.assertEqual(tree.calls, 0)
        bad_spec = lint_spec(extra=("```lightjob-context", "not-a-valid-ref", "```"))
        self.assertEqual(lint.context_read_names(tree, bad_spec), set())
        self.assertEqual(tree.calls, 0)
        rich = lint_spec(extra=(
            "```lightjob-context",
            "src/a.py:1-2",
            "src/a.py:3-3",
            "src/a.py:4-4",
            "src/a.py:1-99",
            "src/missing.py:1-2",
            "src/mat.rs#TileKind",
            "src/mat.rs#MaterialId",
            "src/mat.rs#Boxed",
            "src/mat.rs#NOPE",
            "```",
        ))
        names = lint.context_read_names(tree, rich)
        self.assertEqual(tree.calls, 1)
        self.assertTrue({"alpha_fn", "CONST_A", "CONST_B", "TileKind", "AshlarStone", "MaterialId", "ASHLAR_STONE",
                         "new", "Boxed", "inner_val", "MAX_CAP"} <= names)
        self.assertNotIn("beta_fn", names)
        self.assertNotIn("sibling_helper", names)
        self.assertNotIn("FAKE_CONST", names)

    def test_pinned_suppression_for_rust_context_and_sibling_still_warned(self):
        repo, commit = make_repo(self.folder, {
            "src/mat.rs": RUST_CONTEXT_FILE,
            "tests/mat.rs": RUST_CONTEXT_TEST,
        })
        tree = CountingTree(repo, commit)
        self.addCleanup(tree.close)
        spec = lint_spec(
            requirements=("R1: read `MaterialId::ASHLAR_STONE`, `MaterialId::new(arg)`, `input.torch_toggle`, "
                          "`TileKind::AshlarStone`, `Boxed::MAX_CAP`, `context_fn`, and `sibling_helper`.",),
            gate=("cargo test",),
            scope=("src/**",),
            extra=(
                "```lightjob-context",
                "src/mat.rs#MaterialId",
                "src/mat.rs#InputState",
                "src/mat.rs#TileKind",
                "src/mat.rs#Boxed",
                "src/mat.rs#context_fn",
                "```",
            ),
        )
        found = [w["text"] for w in lint.warnings(tree, SPEC, spec.encode()) if w["code"] == "pinned"]
        self.assertEqual(found, ["sibling_helper"])
        ranged = lint_spec(
            requirements=("R1: read `input.torch_toggle` and `sibling_helper`.",),
            gate=("cargo test",),
            scope=("src/**",),
            extra=("```lightjob-context", "src/mat.rs:10-14", "```"),
        )
        found_ranged = [w["text"] for w in lint.warnings(tree, SPEC, ranged.encode()) if w["code"] == "pinned"]
        self.assertEqual(found_ranged, ["sibling_helper"])

    def test_context_fn_does_not_pull_impl_blocks(self):
        repo, commit = make_repo(self.folder, {
            "src/mat.rs": b"pub fn context_fn() {}\nimpl context_fn {\n    pub const LEAK_CONST: u8 = 1;\n}\n",
        })
        tree = CountingTree(repo, commit)
        self.addCleanup(tree.close)
        spec = lint_spec(extra=("```lightjob-context", "src/mat.rs#context_fn", "```"))
        names = lint.context_read_names(tree, spec)
        self.assertEqual(names, {"context_fn"})


class CallSuffixEnumerationTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def test_existing_names_with_call_or_index_suffix_are_not_enumerated(self):
        repo, commit = make_repo(self.folder, {
            "src/server.py": b"def job_gate(): pass\ndef job_brief(): pass\ndef job_post(): pass\n",
            "tests/test_server.py": b"TOOLS = ['job_gate', 'job_brief', 'job_post']\n",
        })
        tree = CountingTree(repo, commit)
        self.addCleanup(tree.close)
        spec = lint_spec(
            requirements=('R1: call `job_gate(full=true)` and check `job_brief["gate"]` and `fn(job_shiny)`.',),
            gate=("python -m unittest discover -s tests -q",),
            scope=("src/**",),
        )
        found = [w["text"] for w in lint.warnings(tree, SPEC, spec.encode()) if w["code"] == "enumeration"]
        self.assertEqual(found, [])
        new_spec = lint_spec(
            requirements=("R1: add `job_shiny(full=true)`.",),
            gate=("python -m unittest discover -s tests -q",),
            scope=("src/**",),
        )
        found_new = [w["text"] for w in lint.warnings(tree, SPEC, new_spec.encode()) if w["code"] == "enumeration"]
        self.assertEqual(found_new, ["job_shiny(full=true)"])


class SizeWarningTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def test_thresholds_and_constants(self):
        self.assertEqual(lint.SIZE_RS_LINES, 600)
        self.assertEqual(lint.SIZE_MAX_DIFF, 1000)

    def test_cargo_mutants_size_threshold_and_non_cargo_skips_reads(self):
        rs_300 = b"fn line() {}\n" * 300
        rs_301 = b"fn line() {}\n" * 301
        files_600 = {
            "src/a.rs": rs_300,
            "src/b.rs": rs_300,
            "src/tests/t.rs": rs_300,
            "src/other.py": b"x = 1\n" * 500,
            "outside/big.rs": rs_300,
        }
        repo_600, commit_600 = make_repo(self.folder / "r600", files_600)
        tree_600 = CountingTree(repo_600, commit_600)
        self.addCleanup(tree_600.close)
        spec_cargo = lint_spec(gate=("mutants: cargo", "cargo test"), scope=("src/**",))
        found_600 = [w for w in lint.warnings(tree_600, SPEC, spec_cargo.encode()) if w["code"] == "size"]
        self.assertEqual(found_600, [])

        files_601 = {**files_600, "src/b.rs": rs_301}
        repo_601, commit_601 = make_repo(self.folder / "r601", files_601)
        tree_601 = CountingTree(repo_601, commit_601)
        self.addCleanup(tree_601.close)
        found_601 = [w for w in lint.warnings(tree_601, SPEC, spec_cargo.encode()) if w["code"] == "size"]
        self.assertEqual(len(found_601), 1)
        self.assertEqual(found_601[0]["line"], 12)
        self.assertEqual(found_601[0]["text"], "mutants: cargo")
        self.assertIn("601", found_601[0]["hint"])
        self.assertIn("mutants-budget", found_601[0]["hint"])

        tree_non_cargo = CountingTree(repo_601, commit_601)
        self.addCleanup(tree_non_cargo.close)
        gate_non_cargo = parse_spec(lint_spec(gate=("mutants: 8", "cargo test"), scope=("src/**",)))
        scope = [lint.judge.glob_regex("src/**")]
        self.assertEqual(lint.size_warnings(tree_non_cargo, lint.spec_rows(spec_cargo), scope, gate_non_cargo), [])
        self.assertEqual(tree_non_cargo.calls, 0)

    def test_max_diff_size_threshold_and_invalid_gate(self):
        repo, commit = make_repo(self.folder, {"src/a.py": b"x = 1\n"})
        tree = CountingTree(repo, commit)
        self.addCleanup(tree.close)
        spec_1000 = lint_spec(gate=("max-diff: 1000", "python -m unittest discover -s tests -q"), scope=("src/**",))
        self.assertEqual([w for w in lint.warnings(tree, SPEC, spec_1000.encode()) if w["code"] == "size"], [])

        spec_1001 = lint_spec(
            requirements=("R1: answer() returns 42.",),
            gate=("warm: true", "max-diff: 1001", "python -m unittest discover -s tests -q"),
            scope=("src/**",),
            extra=("```text", "max-diff: 1001", "```"),
        )
        found = [w for w in lint.warnings(tree, SPEC, spec_1001.encode()) if w["code"] == "size"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["line"], 13)
        self.assertEqual(found[0]["text"], "max-diff: 1001")
        self.assertIn("1000", found[0]["hint"])

        spec_invalid = lint_spec(gate=("timeout: x", "max-diff: 1500", "cargo test"), scope=("src/**",))
        self.assertEqual([w for w in lint.warnings(tree, SPEC, spec_invalid.encode()) if w["code"] == "size"], [])
