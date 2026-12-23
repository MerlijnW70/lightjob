import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lightjob import mutants
from lightjob.judge import parse_spec
from lightjob.store import LightjobError
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import FENCE, JobCase, load_tests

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
        self.assertEqual(parse_spec(mutant_spec(["x"])).mutants, 3)
        self.assertIsNone(parse_spec(mutant_spec(["mutants: off", "x"])).mutants)
        for bad in ("0", "101", "ten", "-1", "", "Off", "off now", "no"):
            line = f"mutants: {bad}".strip()
            with self.assertRaises(LightjobError) as caught:
                parse_spec(mutant_spec([line, "x"]))
            self.assertIn(repr(line), str(caught.exception))
            self.assertIn("must read mutants: <n> with n from 1 to 100, or mutants: off", str(caught.exception))

    def test_mutants_imports_before_judge(self):
        root = Path(__file__).resolve().parents[1]
        proc = subprocess.run([sys.executable, "-c", "from lightjob import mutants, judge; print(judge.GateSpec([], []).mutants)"],
                              cwd=root, capture_output=True, text=True)
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "3"), proc.stderr)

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
            self.assertEqual(len(chosen), 3)
            self.assertEqual([m.line for m in chosen], [1, 6, 9])
            self.assertEqual([m.operator for m in chosen], ["True -> False", "< -> <=", "<= -> <"])

    def test_non_python_source_reports_skipped(self):
        diff = "\n".join([
            "+++ b/src/app.js", "@@ -0,0 +1,2 @@", "+export function f(x) {", "+  return x + 1;",
        ])
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            clone = base / "clone"
            clone.mkdir()
            gate = parse_spec(mutant_spec(["node --test"]))
            record, items = mutants.mutation_check(clone, diff, gate, {}, base / "work", base / "logs", None)
            self.assertTrue(record["passed"])
            self.assertEqual(record["made"], 0)
            self.assertEqual(record["unsupported_languages"], [".js"])
            self.assertIn(".js", record["skipped"])
            self.assertEqual(items, [])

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
        self.assertEqual(check["skipped_files"], [])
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
        report = self.judged({"src/data.txt": "text\n", "tests/test_app.py": (
            "import unittest\n\n\nclass AppTests(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n")})
        check = report["checks"]["mutants"]
        self.assertEqual(check["made"], 0)
        self.assertNotIn("skipped", check)
        self.assertEqual([i for i in report["open_items"] if i["kind"] == "mutant"], [])

    def test_failing_baseline_skips_the_check(self):
        report = self.judged({"src/app.py": APP.replace("return 42", "return 41"), "tests/test_app.py": APP_TESTS})
        self.assertFalse(report["checks"]["gate"]["passed"])
        check = report["checks"]["mutants"]
        self.assertEqual(check, {"passed": True, "skipped": "scope or gate failed", "n": 10, "made": 0})
        self.assertEqual([i for i in report["open_items"] if i["kind"] == "mutant"], [])

        diff = "\n".join(["+++ b/src/app.py", "@@ -1,2 +1,2 @@", " def answer():", "+    return 41"])
        direct, items = mutants.mutation_check(
            Path(report["clone"]["path"]), diff, parse_spec(self.spec_text()), {},
            self.base / "direct_work", self.base / "direct_logs", None,
        )
        self.assertEqual(direct["skipped"], "baseline failing")
        self.assertEqual(direct["coverage"]["failed"], ["test_app.AppTests.test_answer"])
        self.assertEqual(direct["killed"] + direct["survived"] + direct["uncovered"], 0)
        self.assertEqual(items, [])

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


class UnreachedFileTests(MutantJobCase):
    def spec_text(self):
        return mutant_spec(self.gate_lines, scope=("src/**", "tests/**", "bench/**"))

    def test_a_file_no_test_executes_is_skipped_and_gives_no_item(self):
        report = self.judged({"bench/x.py": APP, "src/app.py": APP, "tests/test_app.py": APP_TESTS})
        self.assertTrue(report["checks"]["scope"]["passed"], report["checks"]["scope"])
        check = report["checks"]["mutants"]
        self.assertEqual(check["skipped_files"], ["bench/x.py"])
        self.assertEqual({m["file"] for m in check["mutants"]}, {"src/app.py"})
        self.assertEqual((check["n"], check["made"], check["uncovered"]), (10, 6, 1))
        self.assertEqual([(m["line"], m["operator"]) for m in check["mutants"]], [
            (2, "42 -> 43"), (2, "return -> return None"), (6, "< -> <="), (7, "return -> return None"),
            (8, "return -> return None"), (8, "delete statement")])
        self.assertEqual([(i["file"], i["line"], i["verdict"]) for i in report["open_items"]],
                         [("src/app.py", 6, "survived"), ("src/app.py", 7, "uncovered")])

    def test_only_unreached_files_give_no_mutants(self):
        report = self.judged({"bench/x.py": APP, "bench/y.py": LOOP_APP, "tests/test_app.py": (
            "import unittest\n\n\nclass AppTests(unittest.TestCase):\n    def test_alone(self):\n"
            "        self.assertEqual(min(5, 3), 3)\n")})
        self.assertTrue(report["checks"]["gate"]["passed"], report["checks"]["gate"])
        check = report["checks"]["mutants"]
        self.assertEqual(check["skipped_files"], ["bench/x.py", "bench/y.py"])
        self.assertEqual((check["made"], check["mutants"]), (0, []))
        self.assertEqual(report["open_items"], [])


class NoMutantsLineTests(MutantJobCase):
    gate_lines = ["warm: true", UNITTEST_GATE]

    def test_without_the_gate_line_the_check_runs_with_three(self):
        self.assertEqual(self.app.brief(self.job)["gate"]["mutants"], 3)
        report = self.judged({"src/app.py": APP, "tests/test_app.py": APP_TESTS})
        check = report["checks"]["mutants"]
        self.assertEqual({k: check[k] for k in ("n", "made", "killed", "survived", "uncovered", "not_run", "budget")},
                         {"n": 3, "made": 3, "killed": 2, "survived": 0, "uncovered": 1, "not_run": 0, "budget": 60})
        self.assertEqual([(i["kind"], i["line"], i["verdict"]) for i in report["open_items"]],
                         [("mutant", 7, "uncovered")])

    def test_without_the_gate_line_and_no_python_line_made_is_zero(self):
        report = self.judged({"src/data.txt": "text\n"})
        check = report["checks"]["mutants"]
        self.assertEqual((check["n"], check["made"], check["passed"]), (3, 0, True))
        self.assertEqual(report["open_items"], [])


class MutantsOffTests(MutantJobCase):
    gate_lines = ["warm: true", "mutants: off", "python -c \"pass\""]

    def test_off_gives_no_mutants_check(self):
        self.assertEqual(self.app.brief(self.job)["gate"]["mutants"], "off")
        report = self.judged({"src/data.txt": "text\n"})
        self.assertNotIn("mutants", report["checks"])
        self.assertEqual(report["open_items"], [])

    def test_off_skips_added_python_lines_too(self):
        report = self.judged({"src/app.py": APP, "tests/test_app.py": APP_TESTS})
        self.assertNotIn("mutants", report["checks"])
        self.assertEqual(report["open_items"], [])


class MutantsCountTests(MutantJobCase):
    gate_lines = ["warm: true", "mutants: 3", UNITTEST_GATE]

    def test_a_number_sets_n(self):
        self.assertEqual(self.app.brief(self.job)["gate"]["mutants"], 3)
        report = self.judged({"src/app.py": APP, "tests/test_app.py": APP_TESTS})
        check = report["checks"]["mutants"]
        self.assertEqual((check["n"], check["made"]), (3, 3))


def slow_app(seconds):
    return "\n".join(["import time", "", "", "def answer():", "    return 42", "", "", "def slow():",
                      f"    time.sleep({seconds})", "    return 7", ""])


BUDGET, SLOW = 6, 9
SLOW_TESTS = "\n".join([
    "import unittest",
    "",
    "from src.app import answer, slow",
    "",
    "",
    "class SlowTests(unittest.TestCase):",
    "    def test_answer(self):",
    "        self.assertEqual(answer(), 42)",
    "",
    "    def test_slow(self):",
    "        self.assertEqual(slow(), 7)",
    "",
])


class BudgetUnitTests(unittest.TestCase):
    def test_budget_gate_line(self):
        self.assertEqual(parse_spec(mutant_spec(["x"])).mutants_budget, 60)
        self.assertEqual(parse_spec(mutant_spec(["mutants-budget: 1", "x"])).mutants_budget, 1)
        self.assertEqual(parse_spec(mutant_spec(["mutants-budget: 600", "x"])).mutants_budget, 600)
        self.assertEqual(parse_spec(mutant_spec(["mutants-budget: 2.5", "x"])).mutants_budget, 2.5)
        self.assertEqual(parse_spec(mutant_spec(["mutants-budget: 9", "x"])).commands, ["x"])
        for bad in ("0", "0.5", "600.5", "601", "ten", "-1", "", "1e2", "inf", "5 s"):
            line = f"mutants-budget: {bad}".strip()
            with self.assertRaises(LightjobError) as caught:
                parse_spec(mutant_spec([line, "x"]))
            self.assertIn(repr(line), str(caught.exception))
            self.assertIn("must read mutants-budget: <s> with s from 1 to 600 seconds", str(caught.exception))


class CoverageOverBudgetTests(MutantJobCase):
    start_first = True
    gate_lines = ["warm: true", "mutants: 10", f"mutants-budget: {BUDGET}", UNITTEST_GATE]

    def test_the_coverage_run_does_not_count_against_the_budget(self):
        report = self.judged({"src/app.py": slow_app(SLOW), "tests/test_app.py": SLOW_TESTS})
        self.assertTrue(report["checks"]["gate"]["passed"], report["checks"]["gate"])
        check = report["checks"]["mutants"]
        self.assertGreaterEqual(check["coverage"]["seconds"], SLOW)
        self.assertNotIn("skipped", check)
        verdicts = [(m["line"], m["operator"], m["verdict"], m.get("reason")) for m in check["mutants"]]
        self.assertEqual(verdicts, [
            (5, "42 -> 43", "killed", "failed"),
            (5, "return -> return None", "killed", "failed"),
            (9, f"{SLOW} -> {SLOW + 1}", "not_run", "budget"),
            (9, "delete statement", "survived", None),
            (10, "7 -> 8", "not_run", "budget"),
            (10, "return -> return None", "not_run", "budget"),
            (10, "delete statement", "not_run", "budget"),
        ])
        self.assertEqual({k: check[k] for k in ("made", "killed", "survived", "uncovered", "not_run", "budget")},
                         {"made": 7, "killed": 2, "survived": 1, "uncovered": 0, "not_run": 4, "budget": BUDGET})
        self.assertTrue(check["passed"])
        answer = [{"id": report["open_items"][0]["id"], "accept": True, "why": "the sleep is not checked"}]
        self.assertTrue(self.app.verdict(self.job, True, "", answer)["verdict"]["pass"])


MUTANT_RUN_SLOW_APP = "\n".join(["import sys", "import time", "", "", "def answer():", "    return 42", "", "",
                                  "def slow():",
                                  f"    time.sleep({SLOW} if 'mutharness.py' in ' '.join(sys.argv) else 0)",
                                  "    return 7", ""])


class MutantsOverBudgetTests(MutantJobCase):
    start_first = True
    gate_lines = ["warm: true", "mutants: 10", f"mutants-budget: {BUDGET}", UNITTEST_GATE]

    def test_finished_verdicts_count_and_the_rest_are_not_run(self):
        report = self.judged({"src/app.py": MUTANT_RUN_SLOW_APP, "tests/test_app.py": SLOW_TESTS})
        self.assertLess(report["checks"]["gate"]["commands"][0]["seconds"], SLOW)
        check = report["checks"]["mutants"]
        self.assertGreaterEqual(check["coverage"]["seconds"], SLOW)
        verdicts = [(m["line"], m["operator"], m["verdict"], m.get("reason")) for m in check["mutants"]]
        self.assertEqual(verdicts, [
            (6, "42 -> 43", "killed", "failed"),
            (6, "return -> return None", "killed", "failed"),
            (10, f"{SLOW} -> {SLOW + 1}", "not_run", "budget"),
            (10, "0 -> 1", "not_run", "budget"),
            (10, "delete statement", "survived", None),
            (11, "7 -> 8", "not_run", "budget"),
            (11, "return -> return None", "not_run", "budget"),
            (11, "delete statement", "not_run", "budget"),
        ])
        self.assertEqual({k: check[k] for k in ("made", "killed", "survived", "uncovered", "not_run", "budget")},
                         {"made": 8, "killed": 2, "survived": 1, "uncovered": 0, "not_run": 5, "budget": BUDGET})
        self.assertGreaterEqual(check["seconds"], SLOW + BUDGET - 0.1)
        self.assertLess(check["seconds"], 3 * (SLOW + BUDGET))
        items = [(i["kind"], i["line"], i["verdict"]) for i in report["open_items"]]
        self.assertEqual(items, [("mutant", 10, "survived")])
        cache = json.loads((self.base / "state" / "jobs" / self.job / "mutants.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(v["verdict"] for v in cache.values()), ["killed", "killed", "survived"])
        answer = [{"id": report["open_items"][0]["id"], "accept": True, "why": "the sleep is not checked"}]
        self.assertTrue(self.app.verdict(self.job, True, "", answer)["verdict"]["pass"])
