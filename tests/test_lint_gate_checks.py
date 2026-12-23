import sys
import tempfile
import unittest
from pathlib import Path

from lightjob import judge, lint, mutharness
from lightjob.jobs import Lightjob
from lightjob.store import LightjobError
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import FENCE, git, load_tests
from test_lint import SPEC, lint_spec, make_repo

CHECK = "python -m compileall -q src"
STORE_TEST = b"import store\n\n\ndef test_x(self):\n    self.assertEqual(store.max_depth(), 3)\n"
FILES = {"src/store.py": b"x = 1\n", "tests/test_store.py": STORE_TEST}


def env_spec(*lines, requirements=("R1: answer() returns 42.",), gate=(CHECK,)):
    return lint_spec(requirements, gate=gate, scope=("docs/**",), extra=(FENCE + "lightjob-env", *lines, FENCE))


def gate_spec(*lines, requirements=("R1: answer() returns 42.",)):
    return lint_spec(requirements, gate=(*lines, CHECK), scope=("docs/**",))


class GateCheckCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.repo, self.commit = make_repo(self.folder, {SPEC: lint_spec(gate=(CHECK,)).encode(), **FILES})
        self.other, self.other_commit = make_repo(self.folder / "lib", {"a.txt": b"a\n"})
        self.app = Lightjob(self.folder / "state")
        self.job = self.app.post(SPEC, str(self.repo), self.commit, 1, "x")["id"]
        self.app.question(self.job, "Which?")

    def write(self, text):
        (self.repo / SPEC).write_bytes(text.encode("utf-8"))
        git(["commit", "--quiet", "-am", "spec"], self.repo)

    def lint_codes(self, text):
        self.write(text)
        return [(w["code"], w["line"], w["text"]) for w in self.app.lint(SPEC, str(self.repo), "HEAD")]

    def line_of(self, text, line):
        return text.split("\n").index(line) + 1

    def assert_refused(self, message):
        with self.assertRaises(LightjobError) as posted:
            self.app.post(SPEC, str(self.repo), "HEAD", 1, "x")
        with self.assertRaises(LightjobError) as answered:
            self.app.answer(self.job, "q1", "This.", SPEC, "HEAD")
        self.assertEqual([str(posted.exception), str(answered.exception)], [message, message])


class EnvTests(GateCheckCase):
    def test_a_malformed_env_line_is_one_invalid_warning_and_is_refused(self):
        text = env_spec("GOOD=1", "BAD-NAME=1", requirements=("R1: the line `BAD-NAME=1` gives 1 warning.",))
        with self.assertRaises(LightjobError) as caught:
            judge.parse_env(text)
        message = str(caught.exception)
        self.assertIn("'BAD-NAME=1'", message)
        self.assertEqual(self.lint_codes(text), [("invalid", self.line_of(text, "BAD-NAME=1"), message)])
        self.assert_refused(message)

    def test_a_good_env_block_gives_nothing(self):
        self.assertEqual(self.lint_codes(env_spec("GOOD=1")), [])

    def test_an_env_fault_is_reported_beside_a_gate_fault(self):
        text = env_spec("BAD-NAME=1", gate=("timeout: x", CHECK))
        self.assertEqual([line for _, line, _ in self.lint_codes(text)],
                         [self.line_of(text, "timeout: x"), self.line_of(text, "BAD-NAME=1")])


class SiblingTests(GateCheckCase):
    def test_a_missing_folder_is_one_invalid_warning_and_is_refused(self):
        text = gate_spec("sibling: other=../nope@main", requirements=("R1: `main` answers 42.",))
        message = f"sibling other: {self.folder / 'nope'} is not a directory"
        self.assertEqual(self.lint_codes(text),
                         [("invalid", self.line_of(text, "sibling: other=../nope@main"), message)])
        self.assert_refused(message)

    def test_a_missing_commit_is_one_invalid_warning_and_is_refused(self):
        text = gate_spec("sibling: other=../lib/repo@gone", requirements=("R1: `gone` answers 42.",))
        message = f"sibling other: commit 'gone' does not exist in {self.other}"
        self.assertEqual(self.lint_codes(text),
                         [("invalid", self.line_of(text, "sibling: other=../lib/repo@gone"), message)])
        self.assert_refused(message)

    def test_an_existing_sibling_gives_nothing(self):
        for path in ("../lib/repo", self.other.as_posix()):
            for commit in ("HEAD", self.other_commit, self.other_commit[:10]):
                with self.subTest(path=path, commit=commit):
                    text = gate_spec(f"sibling: other={path}@{commit}")
                    for repo in (self.repo, str(self.repo)):
                        self.assertEqual(lint.spec_faults(repo, self.commit, text), [])

    def test_each_sibling_is_checked_with_the_texts_of_prepare_siblings(self):
        blob = git(["rev-parse", "HEAD:a.txt"], self.other)
        lines = ("sibling: a=../nope@main", "sibling: ok=../lib/repo@HEAD", "sibling: b=../lib/repo@gone",
                 "sibling: c=../lib/repo/a.txt@HEAD", f"sibling: d=../lib/repo@{blob}")
        expected = []
        for line in (lines[0], *lines[2:]):
            with self.assertRaises(LightjobError) as caught:
                judge.prepare_siblings({"repo": str(self.repo)}, judge.parse_spec(gate_spec(line)),
                                       self.folder / "work" / "clone", False)
            expected.append(str(caught.exception))
        text = gate_spec(*lines)
        self.assertEqual(lint.spec_faults(str(self.repo), self.commit, text), expected)
        self.assertEqual([line for _, line, _ in self.lint_codes(text)],
                         [self.line_of(text, line) for line in (lines[0], *lines[2:])])

    def test_a_gate_that_does_not_parse_is_reported_once(self):
        text = gate_spec("timeout: x", "sibling: other=../nope@main")
        message = "the gate line 'timeout: x' must give a positive number of seconds"
        self.assertEqual(self.lint_codes(text), [("invalid", self.line_of(text, "timeout: x"), message)])


class FaultLineTests(unittest.TestCase):
    def test_a_fault_points_into_its_own_block(self):
        rows = lint.spec_rows("sibling: a=x 'q'\n```lightjob-gate\nsibling: ab=x@y\nsibling:  a=x@y\n```\n"
                              "```lightjob-env\nq\n```\n")
        cases = [("sibling a: x is not a directory", 4), ("sibling ab: commit 'q' does not exist in x", 3),
                 ("sibling b: x is not a directory", 1), ("the ```lightjob-env line 'q' is malformed", 7),
                 ("the ```lightjob-env line 'zz' is malformed", 6), ("the line 'q' is malformed", 1),
                 ("no sibling a: 'ab'", 3)]
        for message, line in cases:
            with self.subTest(message=message):
                self.assertEqual(lint.fault_line(rows, message), line)


class PytestTests(GateCheckCase):
    def test_pytest_runs(self):
        cases = [("pytest", True), ("pytest.exe", True), ("python -m pytest", True), ("py -3 -m pytest -q", True),
                 (".venv/bin/pytest tests", True), (".venv\\Scripts\\pytest.exe src", False),
                 (".venv\\Scripts\\pytest.exe tests", True), ("pytest -k tests src", False),
                 ("python -m pytest -q tests", True), ("python -m pytest -q src", False),
                 ("pytest tests/unit", True), ("pytest tests/unit/", True), ("pytest ./tests", True),
                 ("pytest .\\tests\\unit", True), ("pytest .", True), ("pytest ./", True), ("pytest test", False),
                 ("pytest unit", False), ("pytest tests/unit/test_a.py", True),
                 ("pytest ./tests/unit/test_a.py", True), ("pytest tests\\unit\\test_a.py", True),
                 ("pytest tests/unit/test_ab.py", False), ("pytest tests/test_a.py", False),
                 ("pytest tests/unit/test_a.py::Case::test_x", True),
                 ("pytest .\\tests\\unit\\test_a.py::test_x[a\\b]", True),
                 ("pytest tests/unit/test_b.py::test_x", False), ("pytest tests::test_x", False),
                 ("pytest src tests", True), ("pytest src lib", False), ("pytest -x --tb=short", True),
                 ("pytest -k tests", True), ("pytest -m pytest src", False), ("pytest --tb short tests", True),
                 ("pytest -q -k x src", False), ("python -m unittest", False), ("python -m unittest tests", False),
                 ("pip install pytest", False), ("python pytest", False), ("python -m", False),
                 ("-m pytest", False), ("pytest-x tests", False), ("xpytest tests", False), ("", False)]
        for command, expected in cases:
            with self.subTest(command=command):
                self.assertIs(lint.pytest_runs(command.split(), "tests/unit/test_a.py"), expected)

    def test_the_examples_of_the_spec(self):
        self.assertIs(lint.pytest_runs("pytest -k tests src".split(), "tests/test_a.py"), False)
        self.assertIs(lint.pytest_runs("python -m pytest -q tests".split(), "tests/test_a.py"), True)

    def test_the_word_after_a_value_option_is_not_positional(self):
        for flag in sorted(mutharness.PYTEST_VALUE_FLAGS):
            with self.subTest(flag=flag):
                self.assertIs(lint.pytest_runs(["pytest", flag, "tests", "src"], "tests/test_a.py"), False)
                self.assertIs(lint.pytest_runs(["pytest", flag, "src"], "tests/test_a.py"), True)

    def test_runs_takes_python_files_to_pytest(self):
        self.assertTrue(lint.runs(["true && pytest -q tests"], "tests/test_a.py"))
        self.assertTrue(lint.runs(["python -m unittest"], "tests/test_a.py"))
        self.assertFalse(lint.runs(["pytest src"], "tests/test_a.py"))
        self.assertFalse(lint.runs(["pytest"], "tests/a.rs"))
        self.assertFalse(lint.runs(["pytest"], "tests/a.js"))

    def test_untested_and_pinned_follow_a_pytest_gate(self):
        for command, expected in (("python -m unittest discover -s tests", "pinned"), ("pytest", "pinned"),
                                  ("python -m pytest -q tests", "pinned"), ("pytest src", "untested")):
            with self.subTest(command=command):
                text = lint_spec(("R1: `max_depth` is 4.",), gate=(command,)) + f"{command}\n"
                self.assertEqual([code for code, _, _ in self.lint_codes(text)], [expected])


if __name__ == "__main__":
    unittest.main()
