import json
import subprocess
import sys
import tempfile
import time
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


class OutsideTests(LintCase):
    def outside(self, line):
        return self.run_lint(lint_spec(extra=(line,)), "outside")

    def test_grit_case_a_constant_used_in_a_test_outside_the_scope(self):
        found = self.outside("Raise `MAX_DEPTH` to 4.")
        self.assertEqual(found, [{"code": "outside", "line": 16, "text": "MAX_DEPTH",
                                  "hint": "MAX_DEPTH is used outside the scope; add those files to the scope, or "
                                          "say in the spec why they need no change",
                                  "files": ["tests/test_café.py"]}])

    def test_shapes_of_names(self):
        self.assertEqual([w["files"] for w in self.outside("`WalkDir` `crate::walk`")],
                         [["tools/walk.py"], ["tools/walk.py"]])
        for line in ("`min_depth`", "`Max_Depth`", "`walkdir`", "`WALKDIR`", "`my_file.txt`", "`a_b`",
                     "`x/y_z`", "`a_b c`", "`Many_Nam`", "`walk.py`"):
            with self.subTest(line=line):
                self.assertEqual(self.outside(line), [])

    def test_names_in_scope_docs_the_spec_or_fences_are_not_warned(self):
        self.assertEqual(self.run_lint(lint_spec(extra=("```text", "`WalkDir`", "```")), "outside"), [])
        self.assertEqual(self.run_lint(lint_spec(scope=("src/**", "tests/**"), extra=("`MAX_DEPTH`",)), "outside"),
                         [])
        self.assertEqual(self.run_lint(lint_spec(scope=("tools/**",), extra=("`WalkDir`",)), "outside"), [])

    def test_the_spec_file_itself_is_not_searched(self):
        found = lint.warnings(self.tree, "tools/walk.py", lint_spec(extra=("`WalkDir`",)).encode())
        self.assertEqual([w for w in found if w["code"] == "outside"], [])

    def test_up_to_five_files_and_one_warning_a_name(self):
        found = self.outside("`Many_Name` and `Many_Name`")
        self.assertEqual(found[0]["files"], [f"tools/many/f{n}.py" for n in range(1, 6)])
        self.assertEqual(len(found), 1)

    def test_big_and_binary_blobs_are_skipped(self):
        for name in ("Only_Big", "Only_Bin", "Late_Nul", "Edge_Size"):
            with self.subTest(name=name):
                files = [w["files"] for w in self.outside(f"`{name}`")]
                self.assertEqual(files, {"Only_Big": [["tools/walk.py"]], "Only_Bin": [["tools/walk.py"]],
                                         "Late_Nul": [["tools/late.bin"]], "Edge_Size": [["tools/edge.txt"]]}[name])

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

    def test_is_name(self):
        self.assertTrue(lint.is_name("a::b", set()))
        self.assertTrue(lint.is_name("aBcd", set()))
        self.assertFalse(lint.is_name("aBc", set()))
        self.assertFalse(lint.is_name("a_bc", {"a_bc"}))


class SpecRowsTests(unittest.TestCase):
    def test_fences_and_lines_are_marked(self):
        self.assertEqual(lint.spec_rows("a\n```x\nb\n```\nc"),
                         [(1, "a", False), (2, "```x", True), (3, "b", True), (4, "```", True), (5, "c", False)])


class LargeRepoTests(unittest.TestCase):
    def test_five_thousand_files_lint_within_five_seconds(self):
        folder = Path(tempfile.mkdtemp())
        repo = folder / "repo"
        repo.mkdir()
        git(["init", "--quiet"], repo)
        spec = lint_spec(extra=("`Wide_Name`",)).encode()
        stream = [b"blob\nmark :1\ndata %d\n%s\n" % (len(spec), spec)]
        for n in range(5000):
            data = b"value %d Wide_Name\n" % n if n == 4321 else b"value %d\n" % n
            stream.append(b"blob\nmark :%d\ndata %d\n%s\n" % (n + 2, len(data), data))
        stream.append(b"commit refs/heads/main\ncommitter T <t@example.invalid> 0 +0000\ndata 4\nbase\n")
        stream.append(b"M 100644 :1 docs/spec.md\n")
        stream += [b"M 100644 :%d data/f%d.txt\n" % (n + 2, n) for n in range(5000)]
        subprocess.run(["git", "fast-import", "--quiet"], cwd=repo, input=b"".join(stream), env=GIT_ENV,
                       check=True, capture_output=True)
        (repo / "docs").mkdir()
        (repo / "docs" / "spec.md").write_bytes(spec)
        started = time.monotonic()
        found = Lightjob(folder / "state").lint(SPEC, str(repo), "refs/heads/main")
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual([w["files"] for w in found], [["data/f4321.txt"]])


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
