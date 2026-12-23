import hashlib
import importlib.util
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from lightjob import cargomutants, mutants, mutharness
from lightjob.judge import GateSpec
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import load_tests

UNITTEST_GATE = "python -m unittest discover -s tests"
PYTEST_GATE = f'"{sys.executable}" -m pytest -q tests'
ANSWER = "def answer():\n    return 42\n"
ANSWER_DIFF = "+++ b/src/app.py\n@@ -0,0 +1,2 @@\n+def answer():\n+    return 42"
COUNT = "def count(n):\n    i = 0\n    while i != n:\n        i += 1\n    return i\n"
COUNT_DIFF = "+++ b/src/app.py\n@@ -0,0 +4 @@\n+        i += 1"
SLOW_IMPORT_TESTS = "\n".join([
    "import time",
    "import unittest",
    "",
    "from src.app import answer",
    "",
    "time.sleep(2)",
    "",
    "",
    "class AppTests(unittest.TestCase):",
    "    def test_answer(self):",
    "        answer()",
    "",
])
SLOW_FIXTURE_TESTS = "\n".join([
    "import time",
    "",
    "import pytest",
    "",
    "from src.app import answer",
    "",
    "",
    "@pytest.fixture",
    "def slow():",
    "    time.sleep(2)",
    "",
    "",
    "def test_answer(slow):",
    "    answer()",
    "",
])
COUNT_TESTS = "\n".join([
    "import unittest",
    "",
    "from src.app import count",
    "",
    "",
    "class CountTests(unittest.TestCase):",
    "    def test_count(self):",
    "        self.assertEqual(count(3), 3)",
    "",
])


class Ended(Exception):
    pass


class Exited(Exception):
    pass


def private_copy(module):
    copy = importlib.util.module_from_spec(module.__spec__)
    module.__spec__.loader.exec_module(copy)
    return copy


def ran(seconds, tests=None, **more):
    outcome = None if tests is None else {"tracer": "settrace", "tests": tests, "failed": [], "hits": {}}
    return {"exit_code": 0, "timed_out": False, "seconds": seconds, "outcome": outcome, "log": "x.log", **more}


def timed(**seconds):
    return [{"id": name, "seconds": value} for name, value in seconds.items()]


class CloneCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.clone = self.base / "clone"

    def write(self, rel, text):
        path = self.clone / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def check(self, module, diff, command=UNITTEST_GATE, n=10, budget=60, cache=None):
        gate = GateSpec([], [command], mutants=n, mutants_budget=budget)
        return module.mutation_check(self.clone, diff, gate, {}, self.base / "work", self.base / "logs", cache)[0]


class StartupTests(unittest.TestCase):
    def cover(self, listed, *covers):
        runs = {"list": listed, **{f"cover-{index + 1}": run for index, run in enumerate(covers)}}
        own = private_copy(mutants)
        own.run_harness = lambda request, folder, name, *args, **options: runs[name]
        own.cover_groups = lambda ids, n: [ids[index::len(covers)] for index in range(len(covers))]
        return own.parallel_cover([], [], "auto", Path("work"), "clone", {}, 60, "logs")

    def test_startup_adds_the_time_outside_the_tests_of_every_group(self):
        listed = ran(1.0, outcome={"tests": ["a", "b", "c", "d", "e"]})
        slow = [ran(4.5, timed(a=1.0, e=0.5)), ran(5.0, timed(b=2.0)), ran(3.0, timed(c=0.0))]
        self.assertEqual(self.cover(listed, *slow)["startup"], 7)
        self.assertEqual(self.cover(listed, *slow, ran(0.75, timed(d=0.25)))["startup"], 7)
        self.assertEqual(self.cover(listed, ran(1.0, timed(a=2.0)), *slow[1:])["startup"], 5)
        self.assertEqual(self.cover(listed, ran(1.0, timed(a=2.0)))["startup"], 1)

    def test_startup_without_tests_and_without_coverage(self):
        empty = self.cover(ran(1.5, outcome={"tests": []}))
        self.assertEqual((empty["startup"], empty["groups"], empty["outcome"]["tests"]), (1.5, 0, []))
        self.assertIsNone(self.cover(ran(1.5, outcome={"tests": ["a"]}), ran(1.0))["outcome"])


class ProcessLimitTests(CloneCase):
    def setUp(self):
        super().setUp()
        self.write("src/app.py", ANSWER)
        self.write("src/helper.py", "x = 1\n")
        self.write("tests/test_app.py", "x = 1\n")
        self.result = ran(1.0, exit_code=None, timed_out=True)
        self.timeouts = []

    def faked(self, budget=60, cache=None):
        coverage = {"tracer": "settrace", "tests": timed(t=0.50049), "failed": [],
                    "hits": {mutants.norm(self.clone / "src/app.py"): {"2": ["t"]}}}
        cover = {**ran(9.0), "outcome": coverage, "groups": 1, "startup": 3.0}

        def harness(request, folder, name, cwd, env, timeout, log_path, python=None):
            self.timeouts.append(timeout)
            return self.result

        (self.base / "work" / "mutants").mkdir(parents=True, exist_ok=True)
        own = private_copy(mutants)
        own.parallel_cover = lambda *args, **options: cover
        own.run_harness = harness
        own.time = SimpleNamespace(monotonic=lambda: 0.0)
        return self.check(own, ANSWER_DIFF, n=1, budget=budget, cache=cache)

    def verdict(self, **options):
        entry = self.faked(**options)["mutants"][0]
        return entry["verdict"], entry["reason"], entry["limit"]

    def test_the_process_limit_adds_startup_and_the_entry_keeps_the_test_limit(self):
        self.assertEqual(self.verdict(), ("killed", "timeout", 2.001))
        self.assertAlmostEqual(self.timeouts[0], 13.00098)

    def test_a_process_stopped_by_the_budget_is_not_run(self):
        self.assertEqual(self.verdict(budget=12), ("not_run", "budget", 2.001))
        self.assertEqual(self.timeouts, [12])
        self.assertEqual(self.verdict(budget=2 * 0.50049 + 1 + 6 + 5), ("killed", "timeout", 2.001))

    def test_a_cached_kill_runs_again_after_another_source_file_changed(self):
        self.result = ran(1.0, exit_code=1, outcome={"killed": True})
        cache = self.base / "mutants.json"
        self.assertEqual([self.faked(cache=cache)["cached"] for _ in range(2)], [0, 1])
        self.write("README.md", "text\n")
        self.write("venv/lib.py", "x = 1\n")
        self.write(".tox/lib.py", "x = 1\n")
        self.assertEqual(self.faked(cache=cache)["cached"], 1)
        self.write("src/helper.py", "x = 2\n")
        again = self.faked(cache=cache)
        self.assertEqual((again["cached"], again["killed"], len(self.timeouts)), (0, 1, 2))
        (self.clone / "src/helper.py").rename(self.clone / "src/other.py")
        self.assertEqual([self.faked(cache=cache)["cached"] for _ in range(2)], [0, 1])

    def test_test_context_keeps_its_value(self):
        self.write("a_test.py", "y = 2\n")
        want = b'unittest\0["-v"]\0'
        for rel in ("a_test.py", "tests/test_app.py"):
            want += rel.encode("utf-8") + b"\0" + (self.clone / rel).read_bytes() + b"\0"
        self.assertEqual(mutants.test_context(self.clone, "unittest", ["-v"]), hashlib.sha256(want).hexdigest())


class RealRunTests(CloneCase):
    def verdicts(self, app, tests, diff, command=UNITTEST_GATE):
        self.write("src/app.py", app)
        self.write("tests/test_app.py", tests)
        found = self.check(mutants, diff, command)["mutants"]
        return [(m["operator"], m["verdict"], m.get("reason"), m.get("test")) for m in found]

    def test_a_slow_import_kills_no_mutant(self):
        self.assertEqual(self.verdicts(ANSWER, SLOW_IMPORT_TESTS, ANSWER_DIFF), [
            ("42 -> 43", "survived", None, None), ("return -> return None", "survived", None, None)])

    def test_a_slow_fixture_kills_no_mutant(self):
        self.assertEqual(self.verdicts(ANSWER, SLOW_FIXTURE_TESTS, ANSWER_DIFF, PYTEST_GATE), [
            ("42 -> 43", "survived", None, None), ("return -> return None", "survived", None, None)])

    def test_an_endless_loop_is_killed_by_the_limit_of_its_test(self):
        name = "test_app.CountTests.test_count"
        self.assertEqual(self.verdicts(COUNT, COUNT_TESTS, COUNT_DIFF), [("1 -> 2", "killed", "timeout", name)])


class PytestClockTests(CloneCase):
    def test_only_the_call_phase_counts_against_the_limit(self):
        self.write("app.py", "")
        own = private_copy(mutharness)
        written = []
        clock = SimpleNamespace(now=0.0, sleep=None, perf_counter=lambda: clock.now)
        seen = []

        def look(phase, seconds):
            clock.now += seconds
            clock.sleep = mock.Mock(side_effect=[None, Ended])
            try:
                own.threading.Thread.call_args.kwargs["target"]()
            except Ended:
                seen.append((phase, None))
            except Exited:
                seen.append((phase, written[-1]["timeout"]))

        class Body:
            def pytest_runtest_setup(self):
                look("setup", 5)

            def pytest_runtest_call(self):
                look("call", 1)
                look("call", 1)

            def pytest_runtest_teardown(self):
                look("teardown", 5)

        def main(args, plugins):
            manager = pytest.PytestPluginManager()
            for plugin in (*plugins, Body()):
                manager.register(plugin)
            item = SimpleNamespace(nodeid="t")
            manager.hook.pytest_runtest_setup(item=item)
            manager.hook.pytest_runtest_call(item=item)
            manager.hook.pytest_runtest_teardown(item=item, nextitem=None)
            return 0

        request = {"source": str(self.clone / "app.py"), "target": "app.py", "out": "out.json", "limits": {"t": 1.5},
                   "tests": ["t"]}
        own.time = clock
        own.sys = SimpleNamespace(meta_path=[])
        own.os = SimpleNamespace(path=os.path, _exit=mock.Mock(side_effect=Exited))
        own.threading = SimpleNamespace(Lock=threading.Lock, Thread=mock.Mock())
        own.write_json_atomic = lambda path, payload: written.append(payload)
        with mock.patch.object(pytest, "main", main):
            result = own.pytest_run(request)
        self.assertEqual(seen, [("setup", None), ("call", None), ("call", "t"), ("teardown", None)])
        self.assertEqual(result, {"ran": 1, "failures": [], "missing": [], "killed": False})


class CargoContextTests(CloneCase):
    def test_every_rust_source_and_manifest_outside_build_folders_counts(self):
        files = ("Cargo.toml", "Cargo.lock", "src/lib.rs", "src/target/mod.rs", "tests/it.rs", "crates/a/Cargo.toml",
                 "crates/a/Cargo.lock", "crates/a/src/lib.rs", "fuzz/Cargo.toml")
        for rel in files:
            self.write(rel, "one\n")
        seen = [cargomutants.context_sha(self.clone, "27", ["-a"]), cargomutants.context_sha(self.clone, "28", ["-a"]),
                cargomutants.context_sha(self.clone, "27", ["-b"])]
        for rel in files:
            self.write(rel, "two\n")
            seen.append(cargomutants.context_sha(self.clone, "27", ["-a"]))
        (self.clone / "crates/a").rename(self.clone / "crates/b")
        seen.append(cargomutants.context_sha(self.clone, "27", ["-a"]))
        self.assertEqual(len(set(seen)), 13)
        for rel in ("target/debug/build/x.rs", "fuzz/target/x.rs", "crates/b/target/Cargo.toml", ".cargo/a.rs",
                    "notes.txt", "src/lib.rs.txt"):
            self.write(rel, "one\n")
        self.assertEqual(cargomutants.context_sha(self.clone, "27", ["-a"]), seen[-1])


class SourceLineTests(unittest.TestCase):
    def test_test_files_are_not_mutated(self):
        paths = ("src/a.py", "src/test_a.py", "src/a_test.py", "test/a.py", "tests/a.py", "conftest.py", "src/a.txt")
        diff = "\n".join(f"+++ b/{path}\n@@ -0,0 +1 @@\n+x = 1" for path in paths)
        self.assertEqual(mutants.mutant_paths(diff), {"src/a.py": {1}})

    def test_lines_end_as_in_python(self):
        self.assertEqual(mutants.split_lines("a\r\nb\rc\n\r\r\n\nd\fe"), ["a\r\n", "b\r", "c\n", "\r", "\r\n", "\n", "d\fe"])
        self.assertEqual(mutants.split_lines(""), [])

    def test_every_python_line_of_a_wanted_git_line_is_wanted(self):
        self.assertEqual([m.line for m in mutants.file_mutants("src/b.py", b"y = 1\rz = 2\r", {1})], [1, 1, 2, 2])
        data = b"y = 1\rz = 2\nw = 3\r\nv = 4"
        for wanted, lines in (({1}, {1, 2}), ({2}, {3}), ({3}, {4}), ({4}, set())):
            self.assertEqual({m.line for m in mutants.file_mutants("src/b.py", data, wanted)}, lines)
        changed = [m.source for m in mutants.file_mutants("src/b.py", data, {1}) if m.operator == "2 -> 3"]
        self.assertEqual(changed, ["y = 1\rz = 3\nw = 3\r\nv = 4"])


if __name__ == "__main__":
    unittest.main()
