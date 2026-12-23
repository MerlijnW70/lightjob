import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from lightjob import judge
from lightjob.judge import MAX_LOAD, MAX_REPEAT, MIN_REPEAT, parse_spec, repeat_check
from lightjob.server import judge_answer
from lightjob.store import LightjobError
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import GATE_ANSWER, ROOT, JobCase, git, load_tests, make_spec, private_copy

FLAKY = ("python -c \"import pathlib; p = pathlib.Path('count.txt'); n = int(p.read_text()) + 1 if p.exists() "
         "else 1; p.write_text(str(n)); print('run', n); raise SystemExit(1 if n % 3 == 0 else 0)\"")
FAIL_FAST = "python -c \"raise SystemExit(3)\""


class FlakyRepeatTests(JobCase):
    start_first = True
    gate_lines = [GATE_ANSWER, "repeat: 6", FLAKY]

    def test_one_failing_run_in_three_fails_the_check_and_shows_its_output(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        report = self.app.judge(self.job)
        self.assertTrue(report["checks"]["gate"]["passed"], report["checks"]["gate"])
        check = report["checks"]["repeat"]
        self.assertFalse(check["passed"])
        self.assertEqual({k: check[k] for k in ("n", "load", "runs", "failed", "command")},
                         {"n": 6, "load": 0, "runs": 6, "failed": [2, 5], "command": FLAKY})
        self.assertEqual(len(check["seconds"]), 6)
        self.assertTrue(all(isinstance(s, float) and s > 0 for s in check["seconds"]))
        self.assertEqual(check["detail"], "run 3")
        self.assertFalse(report["passed"])
        self.assertEqual(judge_answer(report)["checks"]["repeat"], {"passed": False, "failed": "run 3"})
        with self.assertRaisesRegex(LightjobError, "the repeat check\\(s\\) failed"):
            self.app.verdict(self.job, True, "", [])


class StableRepeatTests(JobCase):
    start_first = True
    gate_lines = [GATE_ANSWER, "repeat: 3", "load: 2"]

    def test_a_stable_command_passes_beside_the_load(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        report = self.app.judge(self.job)
        check = report["checks"]["repeat"]
        self.assertEqual({k: check[k] for k in ("passed", "n", "load", "runs", "failed", "command")},
                         {"passed": True, "n": 3, "load": 2, "runs": 3, "failed": [], "command": GATE_ANSWER})
        self.assertNotIn("detail", check)
        self.assertEqual(len(check["seconds"]), 3)
        self.assertTrue(report["passed"])
        self.assertEqual(judge_answer(report)["checks"]["repeat"], {"passed": True})
        self.assertTrue(self.app.verdict(self.job, True, "", [])["verdict"]["pass"])

    def test_a_failing_gate_runs_no_repeat(self):
        self.app.deliver(self.job, self.delivery({"src/app.py": "def answer():\n    return 41\n"}))
        report = self.app.judge(self.job)
        self.assertFalse(report["checks"]["gate"]["passed"])
        self.assertNotIn("repeat", report["checks"])


class FastLineRepeatTests(JobCase):
    gate_lines = [GATE_ANSWER, "fast: " + FAIL_FAST, "repeat: 2"]

    def test_the_repeat_runs_the_last_full_command_not_the_fast_one(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        check = self.app.judge(self.job)["checks"]["repeat"]
        self.assertEqual((check["passed"], check["command"], check["runs"]), (True, GATE_ANSWER, 2))


class RepeatCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.base = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_busy_processes_stop_after_a_failing_run(self):
        started = []
        check = repeat_check(FAIL_FAST, self.base, 30, 2, 1, self.base / "logs", {}, started)
        self.assertEqual((check["passed"], check["runs"], check["failed"], check["load"]), (False, 2, [1, 2], 1))
        self.assertEqual(len(started), 1)
        self.assertTrue(all(proc.poll() is not None for proc in started))
        self.assertTrue((self.base / "logs" / "repeat-2.log").is_file())

    def test_the_last_twenty_lines_of_the_first_failing_run(self):
        command = "python -c \"[print('line', i) for i in range(30)]; raise SystemExit(2)\""
        check = repeat_check(command, self.base, 30, 2, 0, self.base / "logs", {})
        self.assertEqual(check["detail"], "\n".join(f"line {i}" for i in range(10, 30)))


ORPHAN_PARENT = "\n".join([
    "import sys, threading, time",
    "sys.path.insert(0, sys.argv[1])",
    "from pathlib import Path",
    "from lightjob.judge import repeat_check",
    "started = []",
    "def report():",
    "    while not started:",
    "        time.sleep(0.02)",
    "    print(started[0].pid, flush=True)",
    "threading.Thread(target=report, daemon=True).start()",
    "repeat_check('python -c \"import time; time.sleep(20)\"', Path(sys.argv[2]), 20, 1, 1, Path(sys.argv[2]), {}, started)",
    "",
])


def gone_within(pid, seconds):
    if os.name == "nt":
        import ctypes
        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x00100000, False, pid)
        if not handle:
            return True
        try:
            return kernel.WaitForSingleObject(handle, int(seconds * 1000)) == 0
        finally:
            kernel.CloseHandle(handle)
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


class OrphanLoadTests(unittest.TestCase):
    def test_busy_processes_stop_when_their_parent_is_killed(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            parent = subprocess.Popen([sys.executable, "-c", ORPHAN_PARENT, str(ROOT), tmp], stdout=subprocess.PIPE,
                                      text=True)
            busy = int(parent.stdout.readline())
            parent.kill()
            parent.wait()
            parent.stdout.close()
            gone = gone_within(busy, 10)
            if not gone:
                os.kill(busy, signal.SIGTERM)
            self.assertTrue(gone)


class RepeatTimeoutTests(unittest.TestCase):
    start_first = True

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.base = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_each_run_gets_the_gate_timeout(self):
        started, limits, clock = [], [], [100.0]

        def run(command, cwd, timeout, log_path, env):
            limits.append(timeout)
            clock[0] += 2.5
            return judge.run_gate_command(command, cwd, timeout, log_path, env)

        own = private_copy(judge)
        own.time = SimpleNamespace(monotonic=lambda: clock[0])
        own.run_gate_command = run
        check = own.repeat_check("python -c \"import time; time.sleep(30)\"", self.base, 2, 2, 1, self.base / "logs",
                                 {}, started)
        self.assertEqual(limits, [2, 1.5])
        self.assertEqual((check["passed"], check["runs"], check["failed"]), (False, 2, [1, 2]))
        self.assertGreaterEqual(check["seconds"][0], 1.9)
        self.assertGreaterEqual(check["seconds"][1], 1.4)
        self.assertIn("killed after the time limit", check["detail"])
        self.assertTrue(all(proc.poll() is not None for proc in started))


class RepeatLineTests(unittest.TestCase):
    def test_values_are_parsed(self):
        self.assertEqual((parse_spec(make_spec([GATE_ANSWER])).repeat, parse_spec(make_spec([GATE_ANSWER])).load),
                         (0, 0))
        spec = parse_spec(make_spec([GATE_ANSWER, "repeat: 2", "load: 0"]))
        self.assertEqual((spec.repeat, spec.load, spec.commands), (2, 0, [GATE_ANSWER]))
        spec = parse_spec(make_spec([GATE_ANSWER, "repeat: 50", "load: 256"]))
        self.assertEqual((spec.repeat, spec.load), (50, 256))
        self.assertEqual(parse_spec(make_spec([GATE_ANSWER, "load: auto"])).load, max(0, (os.cpu_count() or 1) - 1))
        self.assertEqual((MIN_REPEAT, MAX_REPEAT, MAX_LOAD), (2, 50, 256))

    def test_bad_values_are_refused(self):
        for line in ("repeat: 1", "repeat: 51", "repeat: two", "repeat:", "repeat: -3"):
            with self.assertRaises(LightjobError) as caught:
                parse_spec(make_spec([GATE_ANSWER, line]))
            self.assertIn(f"the gate line {line!r} must read repeat: <n> with n from 2 to 50", str(caught.exception))
        for line in ("load: 257", "load: -1", "load: some", "load:", "load: 1.5"):
            with self.assertRaises(LightjobError) as caught:
                parse_spec(make_spec([GATE_ANSWER, line]))
            self.assertIn(f"the gate line {line!r} must read load: <k> with k from 0 to 256, or load: auto",
                          str(caught.exception))


class BadRepeatLineTests(JobCase):
    def post_spec(self, lines):
        (self.repo / "docs" / "other.md").write_text(make_spec([GATE_ANSWER, *lines]), encoding="utf-8")
        git(["add", "-A"], self.repo)
        git(["commit", "--quiet", "-m", "other spec"], self.repo)
        return self.app.post("docs/other.md", str(self.repo), git(["rev-parse", "HEAD"], self.repo), 1, "other")

    def test_bad_values_are_refused_at_post(self):
        for line, wording in (("repeat: 51", "repeat: <n> with n from 2 to 50"),
                              ("load: 257", "load: <k> with k from 0 to 256, or load: auto")):
            with self.assertRaises(LightjobError) as caught:
                self.post_spec([line])
            self.assertIn(f"the gate line {line!r} must read {wording}", str(caught.exception))
        self.assertIsInstance(self.post_spec(["repeat: 4", "load: auto"])["id"], str)
