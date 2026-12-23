import os
import socket
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from lightjob import mutants
from lightjob.judge import GateSpec
from lightjob.store import read_json, write_json

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fast_prune import Own
from test_lightjob import load_tests
from test_mutant_verdicts import COUNT, COUNT_DIFF, COUNT_TESTS, UNITTEST_GATE, CloneCase, private_copy, ran, timed

EXPIRED = ran(1.0, exit_code=3, outcome={"killed": True, "timeout": "t"})
STOPPED = ran(1.0, exit_code=None, timed_out=True)
PASSED = ran(1.0, outcome={"killed": False})
FAILED = ran(1.0, exit_code=1, outcome={"killed": True})
CACHED_TIMEOUT = {"verdict": "killed", "reason": "timeout"}
CACHED_FAILURE = {"verdict": "killed", "reason": "failed"}
KILLED_TWICE = {**CACHED_TIMEOUT, "rerun": True}
NO_TIME_LEFT = {"verdict": "not_run", "reason": "timeout", "rerun": True}
TURN_TESTS = "\n".join([
    "import socket",
    "import time",
    "import unittest",
    "",
    "from src.app import values",
    "",
    "",
    "class TurnTests(unittest.TestCase):",
    "    def test_values(self):",
    "        with socket.socket() as turn:",
    "            while True:",
    "                try:",
    "                    turn.bind(('127.0.0.1', PORT))",
    "                    break",
    "                except OSError:",
    "                    time.sleep(0.01)",
    "            time.sleep(0.6)",
    "            self.assertEqual(values(), 1)",
    "",
])
HARNESS_THAT_CRASHES_THE_SECOND_TIME = "\n".join([
    "import json, sys",
    "open('ran', 'x').close()",
    "with open(json.load(open(sys.argv[1]))['out'], 'w') as out:",
    "    out.write('{\"killed\": true, \"timeout\": \"t\"}')",
    "",
])


def assignments(count):
    lines = [f"    v{index} = {index + 10}" for index in range(count)]
    app = "\n".join(["def values():", *lines, "    return 1", ""])
    return app, "\n".join(["+++ b/src/app.py", f"@@ -0,0 +2,{count} @@", *(f"+{line}" for line in lines)])


def shown(record):
    return [{key: entry[key] for key in ("verdict", "reason", "rerun") if key in entry} for entry in record["mutants"]]


class RerunCase(CloneCase):
    def look(self, module, diff, n, budget=60, cache=None):
        gate = GateSpec([], [UNITTEST_GATE], mutants=n, mutants_budget=budget)
        return module.mutation_check(self.clone, diff, gate, {}, self.base / "work", self.base / "logs", cache)

    def counts(self, record):
        return {key: record[key] for key in ("killed", "survived", "not_run", "cached") if record[key]}


class RealRerunTests(RerunCase):
    def test_e1_mutants_that_only_waited_for_each_other_survive(self):
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        app, diff = assignments(8)
        self.write("src/app.py", app)
        self.write("tests/test_app.py", TURN_TESTS.replace("PORT", str(port)))
        own = private_copy(mutants)
        own.os = Own(os, cpu_count=lambda: 8)
        record, items = self.look(own, diff, 8, budget=120)
        self.assertEqual((record["made"], self.counts(record), len(items)), (8, {"survived": 8}, 8))
        self.assertIn({"verdict": "survived", "rerun": True}, shown(record))

    def test_e2_an_endless_loop_is_killed_after_two_runs(self):
        self.write("src/app.py", COUNT)
        self.write("tests/test_app.py", COUNT_TESTS)
        record, items = self.look(mutants, COUNT_DIFF, 1)
        self.assertEqual((shown(record), self.counts(record), items), ([KILLED_TWICE], {"killed": 1}, []))
        self.assertEqual(record["mutants"][0]["test"], "test_app.CountTests.test_count")
        logs = self.base / "logs" / "mutants"
        self.assertEqual(sorted(path.name for path in logs.glob("1*.log")), ["1-again.log", "1.log"])


class FakedRerunTests(RerunCase):
    def setUp(self):
        super().setUp()
        self.write("tests/test_app.py", "x = 1\n")
        (self.base / "work" / "mutants").mkdir(parents=True)
        self.cache = self.base / "mutants.json"

    def covered(self, count):
        app, diff = assignments(count)
        self.write("src/app.py", app)
        hits = {mutants.norm(self.clone / "src/app.py"): {str(line): ["t"] for line in range(2, count + 2)}}
        coverage = {"tracer": "settrace", "tests": timed(t=0.5), "failed": [], "hits": hits}
        own = private_copy(mutants)
        own.os = Own(os, cpu_count=lambda: count)
        own.parallel_cover = lambda *args, **options: {**ran(9.0), "outcome": coverage, "groups": 1, "startup": 3.0}
        return own, diff

    def faked(self, *runs, budget=60, pause=lambda name: None):
        own, diff = self.covered(len(runs))
        left = {f"{index}": list(results) for index, results in enumerate(runs, start=1)}
        clock = SimpleNamespace(now=0.0)
        self.calls = {}
        self.events = []

        def harness(request, folder, name, cwd, env, timeout, log_path, python=None):
            self.events.append(("start", name))
            self.calls[name] = (request, timeout)
            result = left[name.split("-")[1]].pop(0)
            clock.now += result["seconds"]
            pause(name)
            self.events.append(("end", name))
            return result

        own.run_harness = harness
        own.time = SimpleNamespace(monotonic=lambda: clock.now)
        record, items = self.look(own, diff, len(runs), budget=budget, cache=self.cache)
        self.assertEqual([results for results in left.values() if results], [])
        self.assertEqual(len(items), record["survived"])
        return record

    def test_r1_second_runs_start_alone_after_every_first_run_with_the_same_request_and_limits(self):
        record = self.faked([EXPIRED, PASSED], [STOPPED, FAILED], [PASSED],
                            pause=lambda name: time.sleep(0.3 if name == "mutant-3" else 0.05))
        self.assertEqual({name for _, name in self.events[:6]}, {"mutant-1", "mutant-2", "mutant-3"})
        self.assertEqual(self.events[6:], [("start", "mutant-1-again"), ("end", "mutant-1-again"),
                                           ("start", "mutant-2-again"), ("end", "mutant-2-again")])
        for name in ("mutant-1", "mutant-2"):
            self.assertEqual(self.calls[f"{name}-again"], self.calls[name])
        self.assertEqual(self.calls["mutant-1"][1], 13)
        self.assertEqual(shown(record), [{"verdict": "survived", "rerun": True}, {**CACHED_FAILURE, "rerun": True},
                                         {"verdict": "survived"}])
        self.assertEqual(self.counts(record), {"killed": 1, "survived": 2})

    def test_r1_two_timeouts_kill_and_the_output_of_the_first_run_is_not_read_again(self):
        for first in (EXPIRED, STOPPED):
            for second in (EXPIRED, STOPPED):
                self.assertEqual(shown(self.faked([first, second])), [KILLED_TWICE])
        own, diff = self.covered(1)
        own.HARNESS = self.base / "harness.py"
        own.HARNESS.write_text(HARNESS_THAT_CRASHES_THE_SECOND_TIME, encoding="utf-8")
        record, _ = self.look(own, diff, 1)
        self.assertEqual(shown(record), [{"verdict": "killed", "reason": "crashed", "rerun": True}])
        self.assertIn("FileExistsError", (self.base / "logs/mutants/1-again.log").read_text(encoding="utf-8"))

    def test_r2_a_second_run_that_the_budget_stops_is_not_run(self):
        record = self.faked([{**EXPIRED, "seconds": 8.0}, STOPPED], budget=20)
        self.assertEqual([timeout for _, timeout in self.calls.values()], [13, 12])
        self.assertEqual((shown(record), self.counts(record)), ([NO_TIME_LEFT], {"not_run": 1}))
        self.assertEqual(read_json(self.cache), {})

    def test_r3_a_first_run_that_the_budget_stops_has_no_second_run(self):
        record = self.faked([STOPPED], budget=12)
        self.assertEqual((shown(record), self.counts(record)),
                         ([{"verdict": "not_run", "reason": "budget"}], {"not_run": 1}))
        self.assertEqual(read_json(self.cache), {})

    def test_r4_a_timeout_is_not_written_to_the_cache(self):
        for _ in range(2):
            record = self.faked([EXPIRED, STOPPED], [FAILED] if not self.cache.exists() else [])
            self.assertEqual(shown(record), [KILLED_TWICE, CACHED_FAILURE])
            self.assertEqual(list(read_json(self.cache).values()), [CACHED_FAILURE])
        self.assertEqual(self.counts(record), {"killed": 2, "cached": 1})

    def test_e3_a_second_run_that_fails_is_killed_as_failed(self):
        record = self.faked([EXPIRED, {**FAILED, "seconds": 2.0}])
        self.assertEqual((shown(record), self.counts(record)), ([{**CACHED_FAILURE, "rerun": True}], {"killed": 1}))
        self.assertEqual((record["mutants"][0]["seconds"], "test" in record["mutants"][0]), (2.0, False))
        self.assertEqual(list(read_json(self.cache).values()), [CACHED_FAILURE])

    def test_e4_a_timeout_when_no_budget_is_left_is_not_run(self):
        record = self.faked([{**EXPIRED, "seconds": 20.0}], budget=20)
        self.assertEqual((shown(record), self.counts(record)), ([NO_TIME_LEFT], {"not_run": 1}))
        self.assertEqual((record["killed"], read_json(self.cache)), (0, {}))

    def test_e5_a_cached_timeout_of_an_earlier_version_is_not_used(self):
        self.faked([PASSED])
        [key] = read_json(self.cache)
        write_json(self.cache, {key: CACHED_TIMEOUT, "gone": CACHED_TIMEOUT, "kept": CACHED_FAILURE})
        self.assertEqual(self.counts(self.faked([PASSED])), {"survived": 1})
        self.assertEqual(read_json(self.cache), {key: {"verdict": "survived"}, "kept": CACHED_FAILURE})
        again = self.faked([])
        self.assertEqual((shown(again), self.counts(again)), ([{"verdict": "survived"}], {"survived": 1, "cached": 1}))


if __name__ == "__main__":
    unittest.main()
