import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from lightjob import mutants
from lightjob.jobs import Lightjob
from lightjob.judge import parse_spec
from lightjob.store import LightjobError
from test_lightjob import FENCE, JobCase, git

ROOT = Path(__file__).resolve().parents[1]
UNITTEST_GATE = "python -m unittest discover -s tests"

APP = "\n".join([
    "def answer():",
    "    return 42",
    "",
    "",
    "def smaller(a, b):",
    "    if a < b:",
    "        return a",
    "    return b",
    "",
])
APP_TESTS = "\n".join([
    "import unittest",
    "",
    "from src.app import answer, smaller",
    "",
    "",
    "class AppTests(unittest.TestCase):",
    "    def test_answer(self):",
    "        self.assertEqual(answer(), 42)",
    "",
    "    def test_greater_first(self):",
    "        self.assertEqual(smaller(5, 3), 3)",
    "",
])
LOOP_APP = "\n".join([
    "def answer():",
    "    return 42",
    "",
    "",
    "def count(n):",
    "    i = 0",
    "    while i != n:",
    "        i += 1",
    "    return i",
    "",
])
LOOP_TESTS = "\n".join([
    "import unittest",
    "",
    "from src.app import count",
    "",
    "",
    "class LoopTests(unittest.TestCase):",
    "    def test_count(self):",
    "        self.assertEqual(count(3), 3)",
    "",
])
OPERATORS = "\n".join([
    "FLAG = True",
    "LIMIT = 3",
    "",
    "",
    "def pick(a, b, c):",
    "    if a < b and not c:",
    "        return a >= b",
    "    total = a == b or c != a",
    "    return a <= b > c",
    "",
])
NONLOCAL = "\n".join([
    "def outer():",
    "    x = 1",
    "    def inner():",
    "        nonlocal x",
    "        x = 2",
    "    return inner",
    "",
])


def mutant_spec(gate_lines, scope=("src/**", "tests/**")):
    return "\n".join([
        "# Mutant job",
        "",
        "## Requirements",
        "",
        "R1: the code is tested.",
        "",
        FENCE + "lightjob-scope",
        *scope,
        FENCE,
        "",
        FENCE + "lightjob-gate",
        *gate_lines,
        FENCE,
        "",
    ])


def labels(found):
    return [(m.line, m.operator, m.mutated.strip()) for m in found]


class MutantUnitTests(unittest.TestCase):
    def test_gate_line_turns_the_check_on(self):
        self.assertEqual(parse_spec(mutant_spec(["mutants: 10", "x"])).mutants, 10)
        self.assertEqual(parse_spec(mutant_spec(["mutants: 1", "x"])).mutants, 1)
        self.assertEqual(parse_spec(mutant_spec(["mutants: 100", "x"])).mutants, 100)
        self.assertIsNone(parse_spec(mutant_spec(["x"])).mutants)
        for bad in ("0", "101", "ten", "-1", ""):
            with self.assertRaisesRegex(LightjobError, "must read mutants: <n> with n from 1 to 100"):
                parse_spec(mutant_spec([f"mutants: {bad}", "x"]))

    def test_every_operator_in_a_fixed_order(self):
        found = mutants.file_mutants("src/ops.py", OPERATORS.encode("utf-8"), set(range(1, 10)))
        self.assertEqual(labels(found), [
            (1, "True -> False", "FLAG = False"),
            (1, "delete statement", "pass"),
            (2, "3 -> 4", "LIMIT = 4"),
            (2, "delete statement", "pass"),
            (6, "< -> <=", "if a <= b and not c:"),
            (6, "and -> or", "if a < b or not c:"),
            (6, "not x -> x", "if a < b and  c:"),
            (7, ">= -> >", "return a > b"),
            (7, "return -> return None", "return None"),
            (8, "== -> !=", "total = a != b or c != a"),
            (8, "!= -> ==", "total = a == b or c == a"),
            (8, "or -> and", "total = a == b and c != a"),
            (8, "delete statement", "pass"),
            (9, "<= -> <", "return a < b > c"),
            (9, "> -> >=", "return a <= b >= c"),
            (9, "return -> return None", "return None"),
            (9, "delete statement", "pass"),
        ])
        self.assertEqual(labels(found), labels(mutants.file_mutants("src/ops.py", OPERATORS.encode("utf-8"),
                                                                    set(range(1, 10)))))
        self.assertEqual(found[4].stmt_line, 6)
        self.assertEqual(found[4].original, "    if a < b and not c:")

    def test_only_added_lines_and_at_most_n(self):
        found = mutants.file_mutants("src/ops.py", OPERATORS.encode("utf-8"), {2, 9})
        self.assertEqual([m.line for m in found], [2, 2, 9, 9, 9, 9])
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "src").mkdir()
            (Path(tmp) / "src" / "ops.py").write_text(OPERATORS, encoding="utf-8")
            chosen = mutants.make_mutants(tmp, {"src/ops.py": set(range(1, 10))}, 3)
            every = mutants.file_mutants("src/ops.py", OPERATORS.encode("utf-8"), set(range(1, 10)))
            self.assertEqual(labels(chosen), labels(every[:3]))

    def test_python_files_outside_tests_only(self):
        diff = "\n".join([
            "+++ b/src/a.py", "@@ -0,0 +1,2 @@", "+x = 1", "+y = 2",
            "+++ b/tests/test_a.py", "@@ -0,0 +1 @@", "+z = 3",
            "+++ b/pkg/tests/helper.py", "@@ -0,0 +1 @@", "+w = 4",
            "+++ b/README.md", "@@ -0,0 +1 @@", "+v = 5",
        ])
        self.assertEqual(mutants.mutant_paths(diff), {"src/a.py": {1, 2}})

    def test_a_mutant_that_does_not_compile_is_not_counted(self):
        found = mutants.file_mutants("src/n.py", NONLOCAL.encode("utf-8"), set(range(1, 7)))
        broken = [m for m in found if m.line == 2 and m.operator == "delete statement"]
        self.assertEqual(len(broken), 1)
        self.assertFalse(mutants.compiles(broken[0]))
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "src").mkdir()
            (Path(tmp) / "src" / "n.py").write_text(NONLOCAL, encoding="utf-8")
            chosen = mutants.make_mutants(tmp, {"src/n.py": set(range(1, 7))}, 100)
        self.assertEqual(labels(chosen), labels([m for m in found if m is not broken[0]]))

    def test_unittest_command_of_the_gate(self):
        self.assertEqual(mutants.unittest_args(["python -m compileall -q x", "python -m unittest discover -s tests -v"]),
                         ["discover", "-s", "tests", "-v"])
        self.assertEqual(mutants.unittest_args(["python3 -m unittest", "cargo test"]), [])
        self.assertIsNone(mutants.unittest_args(["cargo test", "python -m pytest"]))

    def test_monitoring_and_settrace_give_the_same_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "src").mkdir()
            (base / "tests").mkdir()
            (base / "src" / "app.py").write_text(APP, encoding="utf-8")
            (base / "tests" / "test_app.py").write_text(APP_TESTS, encoding="utf-8")
            target = mutants.norm(base / "src" / "app.py")
            outcomes = {}
            for tracer in ("auto", "settrace"):
                ran = mutants.run_harness({"mode": "cover", "argv": ["discover", "-s", "tests"], "targets": [target],
                                           "tracer": tracer}, base / "work", tracer, base, dict(os.environ), 60,
                                          base / "work" / f"{tracer}.log")
                self.assertEqual(ran["exit_code"], 0, Path(ran["log"]).read_text(encoding="utf-8"))
                outcomes[tracer] = ran["outcome"]
            auto, settrace = outcomes["auto"], outcomes["settrace"]
            self.assertEqual(auto["tracer"], "monitoring" if sys.version_info >= (3, 12) else "settrace")
            self.assertEqual(settrace["tracer"], "settrace")
            self.assertEqual(auto["hits"], settrace["hits"])
            self.assertEqual([t["id"] for t in auto["tests"]], [t["id"] for t in settrace["tests"]])
            hits = auto["hits"][target]
            self.assertEqual(hits["2"], ["test_app.AppTests.test_answer"])
            self.assertEqual(hits["6"], ["test_app.AppTests.test_greater_first"])
            self.assertNotIn("7", hits)
            self.assertEqual(hits["5"], [mutants.IMPORT])
            self.assertEqual(auto["failed"], [])


class MutantJobCase(JobCase):
    gate_lines = ["warm: true", "mutants: 10", UNITTEST_GATE]

    def spec_text(self):
        return mutant_spec(self.gate_lines)

    def judged(self, files):
        self.app.deliver(self.job, self.delivery(files))
        return self.app.judge(self.job)


class MutantJobTests(MutantJobCase):
    def test_survivor_and_uncovered_become_items_and_verdicts_are_cached(self):
        first = self.judged({"src/app.py": APP, "tests/test_app.py": APP_TESTS})
        self.assertTrue(first["checks"]["gate"]["passed"], first["checks"]["gate"])
        check = first["checks"]["mutants"]
        self.assertEqual({k: check[k] for k in ("n", "made", "killed", "survived", "uncovered", "cached")},
                         {"n": 10, "made": 6, "killed": 4, "survived": 1, "uncovered": 1, "cached": 0})
        self.assertIsInstance(check["seconds"], float)
        self.assertEqual(check["workers"], os.cpu_count())
        self.assertEqual(check["coverage"]["tests"], 2)
        verdicts = [(m["line"], m["operator"], m["verdict"], m.get("reason")) for m in check["mutants"]]
        self.assertEqual(verdicts, [
            (2, "42 -> 43", "killed", "failed"),
            (2, "return -> return None", "killed", "failed"),
            (6, "< -> <=", "survived", None),
            (7, "return -> return None", "uncovered", None),
            (8, "return -> return None", "killed", "failed"),
            (8, "delete statement", "killed", "failed"),
        ])
        self.assertEqual([m["tests"] for m in check["mutants"]], [1, 1, 1, 0, 1, 1])
        items = [i for i in first["open_items"] if i["kind"] == "mutant"]
        self.assertEqual([(i["file"], i["line"], i["operator"], i["text"], i["verdict"]) for i in items], [
            ("src/app.py", 6, "< -> <=", "    if a <= b:", "survived"),
            ("src/app.py", 7, "return -> return None", "        return None", "uncovered"),
        ])
        self.assertEqual([i["id"] for i in first["open_items"]], ["item-1", "item-2"])
        clone = Path(first["clone"]["path"])
        self.assertEqual((clone / "src" / "app.py").read_text(encoding="utf-8"), APP)
        status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=clone,
                                capture_output=True, text=True)
        self.assertEqual(status.stdout, "")

        second = self.judged({"src/app.py": APP, "tests/test_app.py": APP_TESTS})
        again = second["checks"]["mutants"]
        self.assertEqual(again["cached"], 6)
        self.assertTrue(all(m["cached"] for m in again["mutants"]))
        self.assertEqual([(m["line"], m["operator"], m["verdict"]) for m in again["mutants"]],
                         [(m["line"], m["operator"], m["verdict"]) for m in check["mutants"]])
        self.assertEqual(len([i for i in second["open_items"] if i["kind"] == "mutant"]), 2)
        cache = json.loads((self.base / "state" / "jobs" / self.job / "mutants.json").read_text(encoding="utf-8"))
        self.assertEqual(len(cache), 6)

    def test_no_added_python_line_gives_made_zero(self):
        report = self.judged({"src/data.txt": "text\n", "tests/test_app.py": APP_TESTS.replace(
            "from src.app import answer, smaller", "answer = smaller = None")})
        check = report["checks"]["mutants"]
        self.assertEqual(check["made"], 0)
        self.assertNotIn("skipped", check)
        self.assertEqual([i for i in report["open_items"] if i["kind"] == "mutant"], [])

    def test_failing_baseline_skips_the_check(self):
        report = self.judged({"src/app.py": APP.replace("return 42", "return 41"), "tests/test_app.py": APP_TESTS})
        self.assertFalse(report["checks"]["gate"]["passed"])
        check = report["checks"]["mutants"]
        self.assertEqual(check["skipped"], "baseline failing")
        self.assertEqual(check["coverage"]["failed"], ["test_app.AppTests.test_answer"])
        self.assertEqual(check["killed"] + check["survived"] + check["uncovered"], 0)
        self.assertEqual([i for i in report["open_items"] if i["kind"] == "mutant"], [])

    def test_a_mutant_that_hangs_is_killed_by_timeout(self):
        report = self.judged({"src/app.py": LOOP_APP, "tests/test_app.py": LOOP_TESTS})
        check = report["checks"]["mutants"]
        by_line = {(m["line"], m["operator"]): m for m in check["mutants"]}
        hang = by_line[(8, "1 -> 2")]
        self.assertEqual((hang["verdict"], hang["reason"]), ("killed", "timeout"))
        self.assertLess(hang["limit"], 3)
        self.assertGreaterEqual(hang["seconds"], hang["limit"])
        self.assertEqual(by_line[(6, "0 -> 1")]["verdict"], "survived")
        self.assertEqual(by_line[(7, "!= -> ==")]["reason"], "failed")


class NoMutantsLineTests(MutantJobCase):
    gate_lines = ["warm: true", UNITTEST_GATE]

    def test_without_the_gate_line_nothing_changes(self):
        report = self.judged({"src/app.py": APP, "tests/test_app.py": APP_TESTS})
        self.assertNotIn("mutants", report["checks"])
        self.assertEqual(report["open_items"], [])
        self.assertNotIn("mutants", self.app.brief(self.job)["gate"])


class MutantSpeedTests(unittest.TestCase):
    def test_ten_mutants_on_this_repository_take_under_ten_seconds(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "origin"
            for folder, pattern in (("lightjob", "*.py"), ("tests", "*.py"), ("docs", "*.md")):
                (repo / folder).mkdir(parents=True)
                for path in sorted((ROOT / folder).glob(pattern)):
                    (repo / folder / path.name).write_bytes(path.read_bytes())
            judge_text = (ROOT / "lightjob" / "judge.py").read_text(encoding="utf-8")
            start = judge_text.index("def glob_regex(pattern):")
            end = judge_text.index("def outside_scope(")
            (repo / "lightjob" / "judge.py").write_text(judge_text[:start] + judge_text[end:], encoding="utf-8")
            (repo / "docs" / "job-speed.md").write_text(mutant_spec(
                ["warm: true", "mutants: 10", "python -m unittest discover -s tests -k UnitTests"],
                ("lightjob/**", "tests/**", "docs/**")), encoding="utf-8")
            git(["init", "--quiet"], repo)
            git(["add", "-A"], repo)
            git(["commit", "--quiet", "-m", "base"], repo)
            commit = git(["rev-parse", "HEAD"], repo)
            app = Lightjob(base / "state")
            job = app.post("docs/job-speed.md", str(repo), commit, 1, "speed")["id"]

            def deliver(n, name, text):
                worker = base / f"worker{n}"
                git(["clone", "--quiet", str(repo), str(worker)], base)
                (worker / name).write_text(text, encoding="utf-8")
                git(["add", "-A"], worker)
                git(["commit", "--quiet", "-m", f"round {n}"], worker)
                out = base / f"delivery{n}"
                git(["format-patch", "--quiet", f"{commit}..HEAD", "-o", str(out / "patches")], worker)
                (out / "notes.md").write_text("# Notes\n", encoding="utf-8")
                app.deliver(job, str(out))
                return app.judge(job)

            warm = deliver(1, "docs/note.md", "warm up\n")
            self.assertEqual(warm["checks"]["mutants"]["made"], 0)
            started = time.monotonic()
            report = deliver(2, "lightjob/judge.py", judge_text)
            total = time.monotonic() - started
            self.assertTrue(report["clone"]["reused"])
            self.assertTrue(report["checks"]["gate"]["passed"], report["checks"]["gate"])
            check = report["checks"]["mutants"]
            print(f"\nmutants: 10 on this repository: made {check['made']}, killed {check['killed']}, "
                  f"survived {check['survived']}, uncovered {check['uncovered']}, mutation check "
                  f"{check['seconds']} s of a {total:.3f} s job_judge", file=sys.stderr)
            self.assertNotIn("skipped", check)
            self.assertEqual(check["made"], 10)
            self.assertEqual(check["killed"] + check["survived"] + check["uncovered"], 10)
            self.assertLess(check["seconds"], 10)


if __name__ == "__main__":
    unittest.main()
