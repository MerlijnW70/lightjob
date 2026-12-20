import sys
import tempfile
import unittest
from pathlib import Path

from lightjob import mutants
from lightjob.judge import parse_spec
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_mutants import APP, LOOP_APP, MutantJobCase, mutant_spec

PYTEST_APP_TESTS = "\n".join([
    "from src.app import answer, smaller",
    "",
    "",
    "def test_answer():",
    "    assert answer() == 42",
    "",
    "",
    "def test_greater_first():",
    "    assert smaller(5, 3) == 3",
    "",
])
PYTEST_LOOP_TESTS = "\n".join([
    "from src.app import count",
    "",
    "",
    "def test_count():",
    "    assert count(3) == 3",
    "",
])


class PytestCommandUnitTests(unittest.TestCase):
    def test_command_detection_and_last_match_wins(self):
        self.assertEqual(
            mutants.test_command(["pytest -q tests"]),
            ("pytest", "pytest", ["-q", "tests"]),
        )
        self.assertEqual(
            mutants.test_command([r"F:\repo\.venv\Scripts\pytest.exe tests\test_a.py"]),
            ("pytest", r"F:\repo\.venv\Scripts\pytest.exe", [r"tests\test_a.py"]),
        )
        self.assertEqual(
            mutants.test_command(["python -m pytest -q"]),
            ("pytest", "python", ["-q"]),
        )
        self.assertEqual(
            mutants.test_command(["python -m unittest discover -s tests", "pytest tests"]),
            ("pytest", "pytest", ["tests"]),
        )
        self.assertEqual(
            mutants.test_command(["pytest tests", "python -m unittest discover -s tests"]),
            ("unittest", "python", ["discover", "-s", "tests"]),
        )
        self.assertIsNone(mutants.test_command(["cargo test", "node --test"]))

    def test_resolve_python_finds_sibling_for_pytest_exe(self):
        with tempfile.TemporaryDirectory() as tmp:
            clone = Path(tmp)
            scripts = clone / ".venv" / "Scripts"
            scripts.mkdir(parents=True)
            py = scripts / "python.exe"
            pt = scripts / "pytest.exe"
            py.write_bytes(b"")
            pt.write_bytes(b"")
            self.assertEqual(
                mutants.resolve_python(r".venv\Scripts\pytest.exe", clone, {}),
                str(py.resolve()),
            )
            self.assertEqual(
                mutants.resolve_python(r".venv\missing\pytest.exe", clone, {}),
                sys.executable,
            )


class PytestMutantJobTests(MutantJobCase):
    gate_lines = ["warm: true", "mutants: 10", f'"{sys.executable}" -m pytest -q tests']

    def spec_text(self):
        return mutant_spec(self.gate_lines)

    def test_pytest_kills_survives_and_marks_uncovered(self):
        report = self.judged({"src/app.py": APP, "tests/test_app.py": PYTEST_APP_TESTS})
        self.assertTrue(report["checks"]["gate"]["passed"], report["checks"]["gate"])
        check = report["checks"]["mutants"]
        self.assertNotIn("skipped", check)
        self.assertEqual(
            {k: check[k] for k in ("n", "made", "killed", "survived", "uncovered")},
            {"n": 10, "made": 6, "killed": 4, "survived": 1, "uncovered": 1},
        )
        items = [(i["file"], i["line"], i["operator"], i["verdict"]) for i in report["open_items"]]
        self.assertEqual(items, [
            ("src/app.py", 6, "< -> <=", "survived"),
            ("src/app.py", 7, "return -> return None", "uncovered"),
        ])

    def test_pytest_failing_baseline_skips(self):
        report = self.judged({"src/app.py": APP.replace("return 42", "return 41"), "tests/test_app.py": PYTEST_APP_TESTS})
        self.assertFalse(report["checks"]["gate"]["passed"])
        self.assertEqual(report["checks"]["mutants"],
                         {"passed": True, "skipped": "scope or gate failed", "n": 10, "made": 0})
        diff = "\n".join(["+++ b/src/app.py", "@@ -1,2 +1,2 @@", " def answer():", "+    return 41"])
        direct, items = mutants.mutation_check(
            Path(report["clone"]["path"]), diff, parse_spec(self.spec_text()), {},
            self.base / "direct_work", self.base / "direct_logs", None,
        )
        self.assertEqual(direct["skipped"], "baseline failing")
        self.assertEqual(direct["coverage"]["failed"], ["tests/test_app.py::test_answer"])
        self.assertEqual(items, [])

    def test_pytest_hanging_mutant_is_killed_by_timeout(self):
        report = self.judged({"src/app.py": LOOP_APP, "tests/test_app.py": PYTEST_LOOP_TESTS})
        check = report["checks"]["mutants"]
        by_line = {(m["line"], m["operator"]): m for m in check["mutants"]}
        hang = by_line[(8, "1 -> 2")]
        self.assertEqual((hang["verdict"], hang["reason"]), ("killed", "timeout"))


if __name__ == "__main__":
    unittest.main()
