import os
import sys
import tempfile
import unittest
from pathlib import Path

from lightjob import judge, lint, mutants
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_mutants import APP, APP_TESTS, MutantJobCase, mutant_spec


MULTI_A = "\n".join([
    "def f(x):",
    "    if x > 0:",
    "        return x",
    "    return 0",
    "",
])
MULTI_B = "\n".join([
    "def g(y):",
    "    if y < 10:",
    "        return y",
    "    return 10",
    "",
])
MULTI_TESTS = "\n".join([
    "import unittest",
    "",
    "from src.a import f",
    "from src.b import g",
    "",
    "",
    "class MultiTests(unittest.TestCase):",
    "    def test_f(self):",
    "        self.assertEqual(f(2), 2)",
    "        self.assertEqual(f(-1), 0)",
    "",
    "    def test_g(self):",
    "        self.assertEqual(g(3), 3)",
    "        self.assertEqual(g(20), 10)",
    "",
])


class CommandSplitAndVenvTests(unittest.TestCase):
    def test_split_command_preserves_windows_paths_and_unquotes(self):
        cmd = r'"C:\Program Files\Python313\python.exe" -m unittest discover -s tests\unit -p "test_*.py"'
        self.assertEqual(
            judge.split_command(cmd),
            [r"C:\Program Files\Python313\python.exe", "-m", "unittest", "discover", "-s", r"tests\unit", "-p", "test_*.py"],
        )

    def test_unittest_command_handles_windows_venv_and_chains(self):
        win = r"F:\grit-robo-bridge\.venv\Scripts\python.exe -m unittest discover -s tests"
        self.assertEqual(
            mutants.unittest_command([win]),
            (r"F:\grit-robo-bridge\.venv\Scripts\python.exe", ["discover", "-s", "tests"]),
        )
        self.assertEqual(mutants.unittest_args([win]), ["discover", "-s", "tests"])

        quoted = r'"C:\My App\.venv\Scripts\python.exe" -m unittest tests\test_a.py'
        self.assertEqual(
            mutants.unittest_command([quoted]),
            (r"C:\My App\.venv\Scripts\python.exe", [r"tests\test_a.py"]),
        )

        chained = r"python -m compileall -q src && F:\repo\.venv\Scripts\python.exe -m unittest discover -s tests -q"
        self.assertEqual(
            mutants.unittest_command([chained]),
            (r"F:\repo\.venv\Scripts\python.exe", ["discover", "-s", "tests", "-q"]),
        )

        posix = ".venv/bin/python3 -m unittest discover -s tests"
        self.assertEqual(
            mutants.unittest_command([posix]),
            (".venv/bin/python3", ["discover", "-s", "tests"]),
        )

    def test_lint_subcommands_preserves_windows_backslashes(self):
        parts = lint.subcommands(r"F:\repo\.venv\Scripts\python.exe -m unittest discover -s tests\unit")
        self.assertEqual(parts, [[r"F:\repo\.venv\Scripts\python.exe", "-m", "unittest", "discover", "-s", r"tests\unit"]])

    def test_resolve_python_prefers_explicit_venv_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            clone = Path(tmp)
            fake = clone / ".venv" / "Scripts" / "python.exe"
            fake.parent.mkdir(parents=True)
            fake.write_bytes(b"")
            self.assertEqual(
                mutants.resolve_python(r".venv\Scripts\python.exe", clone, {}),
                str(fake.resolve()),
            )
            self.assertEqual(
                mutants.resolve_python(sys.executable, clone, {}),
                str(Path(sys.executable).resolve()),
            )
            self.assertEqual(
                mutants.resolve_python(r"Z:\does_not_exist\python.exe", clone, {}),
                sys.executable,
            )

    def test_make_mutants_spreads_round_robin_across_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            (src / "a.py").write_text(MULTI_A, encoding="utf-8")
            (src / "b.py").write_text(MULTI_B, encoding="utf-8")
            (src / "c.py").write_text(APP, encoding="utf-8")
            lines = {
                "src/a.py": set(range(1, 10)),
                "src/b.py": set(range(1, 10)),
                "src/c.py": set(range(1, 10)),
            }
            three = mutants.make_mutants(tmp, lines, 3)
            self.assertEqual([m.file for m in three], ["src/a.py", "src/b.py", "src/c.py"])
            five = mutants.make_mutants(tmp, lines, 5)
            self.assertEqual([m.file for m in five], ["src/a.py", "src/b.py", "src/c.py", "src/a.py", "src/b.py"])

    def test_imports_and_dunder_all_are_not_deleted(self):
        init_src = "import os\nfrom pathlib import Path\n__all__ = ['Path']\n"
        self.assertEqual(mutants.file_mutants("pkg/__init__.py", init_src.encode("utf-8"), {1, 2, 3}), [])

        mod_src = "\n".join([
            "import os",
            "from pathlib import Path",
            "__all__ = ['f']",
            "FLAG = True",
            "a = b = 1",
            "def f(x):",
            "    if x < 5:",
            "        return x",
            "    return 0",
            "",
        ])
        found = mutants.file_mutants("pkg/mod.py", mod_src.encode("utf-8"), set(range(1, 10)))
        self.assertFalse(any(m.line in (1, 2, 3) for m in found))
        self.assertTrue(any(m.line == 4 and m.operator == "True -> False" for m in found))
        self.assertTrue(any(m.line == 5 and m.operator == "delete statement" for m in found))
        self.assertTrue(any(m.line == 7 and m.operator == "< -> <=" for m in found))
        self.assertTrue(any(m.line == 8 and m.operator == "return -> return None" for m in found))


class ExplicitPythonGateTests(MutantJobCase):
    gate_lines = ["warm: true", "mutants: 2", f'"{sys.executable}" -m unittest discover -s tests']

    def spec_text(self):
        return mutant_spec(self.gate_lines)

    def test_explicit_python_path_runs_mutants_across_multiple_files(self):
        report = self.judged({
            "src/a.py": MULTI_A,
            "src/b.py": MULTI_B,
            "tests/test_multi.py": MULTI_TESTS,
        })
        self.assertTrue(report["checks"]["gate"]["passed"], report["checks"]["gate"])
        check = report["checks"]["mutants"]
        self.assertNotIn("skipped", check)
        self.assertEqual(check["made"], 2)
        self.assertEqual([m["file"] for m in check["mutants"]], ["src/a.py", "src/b.py"])


if __name__ == "__main__":
    unittest.main()
