import inspect
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from lightjob import jobs, judge
from lightjob.jobs import JudgingExists, Lightjob, read_status, update_status
from lightjob.server import TOOL_NAMES, evidence_images, judge_answer, tool_result
from lightjob.store import LightjobError, read_json, write_atomic
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import GATE_ANSWER, ROOT, JobCase, load_tests, private_copy

HOLD = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
README = ROOT / "README.md"


def hold_line(name):
    path = (Path(HOLD.name) / name).as_posix()
    return f"python -c \"import os, time; any(os.path.exists('{path}') or time.sleep(0.05) for _ in iter(int, 1))\""


def until(check, seconds=60):
    deadline = time.monotonic() + seconds
    while not check():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        time.sleep(0.05)


def write_status(path, value):
    write_atomic(path, json.dumps(value).encode("utf-8"))


class Counter:
    def __init__(self, fail=0):
        self.calls = []
        self.fail = fail

    def __call__(self, command, **options):
        self.calls.append(options.get("creationflags", options.get("start_new_session")))
        if len(self.calls) <= self.fail:
            raise OSError("start refused")
        return subprocess.Popen(command, **options)


class BackgroundCase(JobCase):
    release_name = None

    def setUp(self):
        super().setUp()
        self.apps = [self.app]
        self.state = self.base / "state"

    def tearDown(self):
        self.release()
        for app in self.apps:
            for proc in list(app.children.values()):
                proc.wait(60)
        super().tearDown()

    def release(self):
        if self.release_name is not None:
            (Path(HOLD.name) / self.release_name).write_text("go", encoding="utf-8")

    def server(self, kind=Lightjob):
        app = kind(self.state)
        self.apps.append(app)
        return app

    def call(self, name, app=None, **arguments):
        result = tool_result(app or self.app, {"name": name, "arguments": {"job": self.job, **arguments}})
        text = result["content"][0]["text"]
        return result["isError"], text

    def status_file(self, n=1):
        return self.app.status_path(self.job, n)


class FinishTests(BackgroundCase):
    def test_a_judging_that_finishes_within_wait(self):
        counter = Counter()
        self.app.popen = counter
        self.app.deliver(self.job, self.delivery(self.good_files()))
        error, text = self.call("job_judge", wait=60)
        self.assertFalse(error, text)
        answer = json.loads(text)
        self.assertTrue(answer["passed"])
        self.assertEqual(Path(answer["report"]), self.app.store.report_path(self.job, 1))
        self.assertEqual(self.app.children, {})
        status = read_json(self.status_file())
        self.assertEqual(status["exit_code"], 0)
        self.assertEqual(sorted(status), ["exit_code", "heartbeat", "pid", "started"])
        self.assertGreaterEqual(status["heartbeat"], status["started"])
        log = self.status_file().with_suffix(".log").read_text(encoding="utf-8")
        self.assertIn(f"lightjob: judging delivery 1 of job {self.job}\n", log)
        self.assertIn(f"lightjob: report {answer['report']}", log)
        self.assertIn(f"lightjob: state directory {self.app.store.root} (from --dir)", log)
        self.assertEqual(self.app.judge_state(self.job), "judged")
        started_calls = len(counter.calls)
        self.assertIn(started_calls, (1, 2) if os.name == "nt" else (1,))
        again = json.loads(self.call("job_judge", wait=0)[1])
        self.assertEqual(again, answer)
        self.assertEqual(len(counter.calls), started_calls)
        self.assertEqual(self.app.status(self.job)["state"], "judged")
        self.assertNotIn("judging", self.app.status(self.job))

    def test_the_child_starts_detached_and_falls_back_without_breakaway(self):
        counter = Counter(fail=1 if os.name == "nt" else 0)
        self.app.popen = counter
        self.app.deliver(self.job, self.delivery(self.good_files()))
        started = self.app.judge_start(self.job)
        self.assertEqual(sorted(started), ["delivery", "job", "pid", "started"])
        self.assertEqual(read_json(self.status_file()), {"started": started["started"], "pid": started["pid"]})
        if os.name == "nt":
            flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW
            self.assertEqual(counter.calls, [flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, flags])
        else:
            self.assertEqual(counter.calls, [True])
        report = self.app.judge_wait(self.job, 60)
        self.assertTrue(report["passed"])

    def test_a_start_refused_twice_leaves_no_status_file(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        self.app.popen = Counter(fail=2)
        with self.assertRaisesRegex(OSError, "start refused"):
            self.app.judge_start(self.job)
        self.assertFalse(self.status_file().exists())
        self.assertEqual(self.app.judge_state(self.job), "none")
        self.app.popen = subprocess.Popen
        self.assertTrue(json.loads(self.call("job_judge", wait=60)[1])["passed"])

    def test_judge_one_from_the_command_line(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        command = [sys.executable, "-m", "lightjob", "--dir", str(self.state), "--judge-one", self.job]
        done = subprocess.run([*command, "1"], cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("jsonrpc", done.stdout)
        self.assertIn("lightjob: report", done.stdout)
        self.assertTrue(self.app.store.report_path(self.job, 1).is_file())
        self.assertFalse(self.status_file().exists())
        again = subprocess.run([*command, "1"], cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(again.returncode, 1)
        self.assertIn("already judged", again.stderr)
        other = subprocess.run([*command, "2"], cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(other.returncode, 1)
        self.assertIn(f"delivery 2 of job {self.job} is not its latest delivery 1", other.stderr)

    def test_judge_start_refuses_as_judge_does(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        spec = self.repo / "docs" / "spec.md"
        original = spec.read_bytes()
        spec.write_bytes(original + b"\nchanged\n")
        with self.assertRaisesRegex(LightjobError, "spec sha256 mismatch"):
            self.app.judge_start(self.job)
        spec.write_bytes(original)
        tar = Path(self.app.store.load_job(self.job)["deliveries"][0]["tar"])
        data = tar.read_bytes()
        tar.write_bytes(data + b"x")
        with self.assertRaisesRegex(LightjobError, "delivery 1 was altered"):
            self.app.judge_start(self.job)
        tar.write_bytes(data)
        self.assertFalse(self.status_file().parent.exists())
        self.app.judge(self.job)
        with self.assertRaisesRegex(LightjobError, "already judged"):
            self.app.judge_start(self.job)


class HeldTests(BackgroundCase):
    release_name = "held"
    gate_lines = [hold_line("held"), GATE_ANSWER]

    def test_a_long_gate_gives_judging_then_the_report_through_a_new_server(self):
        counter, pauses = Counter(), []
        own = private_copy(jobs)
        own.time = SimpleNamespace(monotonic=time.monotonic, time=time.time,
                                   sleep=lambda seconds: (pauses.append(seconds), time.sleep(seconds)))
        self.app = self.server(own.Lightjob)
        self.app.popen = counter
        delivery = self.delivery(self.good_files())
        self.app.deliver(self.job, delivery)
        start = time.monotonic()
        error, text = self.call("job_judge", wait=1)
        self.assertGreaterEqual(time.monotonic() - start, 1)
        answer = json.loads(text)
        self.assertEqual(answer, {"job": self.job, "delivery": 1, "state": "judging", "seconds": answer["seconds"]})
        self.assertGreater(answer["seconds"], 0)
        pid = read_json(self.status_file())["pid"]
        started_calls = len(counter.calls)
        self.assertIn(started_calls, (1, 2) if os.name == "nt" else (1,))
        pauses.clear()
        quick = json.loads(self.call("job_judge", wait=0)[1])
        self.assertEqual([seconds for seconds in pauses if seconds != jobs.READ_PAUSE], [])
        self.assertEqual(quick["state"], "judging")
        self.assertGreater(quick["seconds"], 0)
        self.assertEqual(len(counter.calls), started_calls)
        self.assertEqual(sorted(p.name for p in self.status_file().parent.glob("*.log")), ["1.log"])
        self.assertEqual(read_json(self.status_file())["pid"], pid)
        other = self.server()
        self.assertEqual(other.judge_state(self.job), "running")
        with self.assertRaisesRegex(JudgingExists, f"delivery 1 of job {self.job} is already being judged"):
            other.judge_start(self.job)
        self.assertEqual(json.loads(self.call("job_judge", app=other, wait=0)[1])["state"], "judging")
        self.assertEqual(other.children, {})
        refused = [("job_deliver", {"dir": delivery}), ("job_gate", {"dir": str(self.base)}),
                   ("job_close", {"reason": "stop"}), ("job_verdict", {"pass": False, "reason": "no"}),
                   ("job_pay", {}), ("job_merge", {})]
        for name, arguments in refused:
            with self.subTest(tool=name):
                error, text = self.call(name, **arguments)
                self.assertTrue(error)
                self.assertRegex(text, rf"^job {self.job} is judging delivery 1 for \d+\.\d s; call job_judge to "
                                       "wait for its report, then try again$")
        status = json.loads(self.call("job_status")[1])
        self.assertEqual(sorted(status["judging"]), ["delivery", "seconds"])
        self.assertEqual(status["judging"]["delivery"], 1)
        self.assertGreater(status["judging"]["seconds"], 0)
        self.release()
        report = other.judge_wait(self.job, 60)
        self.assertTrue(report["passed"])
        self.assertEqual(report["path"], str(self.app.store.report_path(self.job, 1)))
        self.assertNotIn("judging", self.app.status(self.job))
        self.assertEqual(len(self.app.store.load_job(self.job)["deliveries"]), 1)


class KilledTests(BackgroundCase):
    release_name = "killed"
    gate_lines = [hold_line("killed"), GATE_ANSWER]

    def test_a_killed_child_fails_once_then_a_new_judging_starts(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        self.assertEqual(json.loads(self.call("job_judge", wait=0)[1])["state"], "judging")
        gate_log = self.app.store.job_dir(self.job) / "logs" / "1" / "gate-1.log"
        until(gate_log.exists)
        pid = read_json(self.status_file())["pid"]
        judge.kill_tree(SimpleNamespace(pid=pid))
        self.app.children[(self.job, 1)].wait(60)
        self.assertEqual(self.app.judge_state(self.job), "running")
        self.app.stale_seconds = 0
        lines = self.status_file().with_suffix(".log").read_text(encoding="utf-8").splitlines()
        answer = json.loads(self.call("job_judge", wait=0)[1])
        self.assertEqual(answer, {"job": self.job, "delivery": 1, "state": "failed", "failure": "unknown",
                                  "log": "\n".join(lines[-20:])})
        self.assertIn(f"lightjob: judging delivery 1 of job {self.job}", answer["log"])
        self.assertFalse(self.status_file().exists())
        self.assertEqual(self.app.children, {})
        self.app.stale_seconds = 60
        self.release()
        answer = json.loads(self.call("job_judge", wait=110)[1])
        while answer.get("state") == "judging":
            answer = json.loads(self.call("job_judge", wait=110)[1])
        self.assertTrue(answer["passed"])
        self.assertNotEqual(read_json(self.status_file())["pid"], pid)


class HeartbeatTests(BackgroundCase):
    release_name = "beat"
    gate_lines = [hold_line("beat"), GATE_ANSWER]

    def test_the_child_writes_a_heartbeat_and_its_exit_code(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        path = self.status_file()
        write_status(path, {"started": 5.0, "pid": 7})
        codes = []
        thread = threading.Thread(target=lambda: codes.append(self.app.run_judging(self.job, 1, 0.1)))
        thread.start()
        try:
            until(lambda: "heartbeat" in read_status(path))
            first = read_status(path)["heartbeat"]
            until(lambda: read_status(path)["heartbeat"] > first)
            self.assertFalse(self.app.store.report_path(self.job, 1).exists())
            self.assertNotIn("exit_code", read_status(path))
        finally:
            self.release()
            thread.join(60)
        self.assertEqual(codes, [0])
        final = read_status(path)
        self.assertEqual((final["started"], final["pid"], final["exit_code"]), (5.0, 7, 0))
        self.assertGreater(final["heartbeat"], first)


class StaleTests(BackgroundCase):
    def setUp(self):
        super().setUp()
        self.app.deliver(self.job, self.delivery(self.good_files()))
        self.status_file().parent.mkdir()

    def write_log(self, count):
        self.status_file().with_suffix(".log").write_text("".join(f"line {i}\n" for i in range(count)),
                                                          encoding="utf-8")

    def test_a_stale_start_without_heartbeat_has_failed(self):
        write_status(self.status_file(), {"started": time.time() - 61, "pid": 0})
        self.write_log(25)
        self.assertEqual(self.app.judge_state(self.job), "failed")
        answer = self.app.judge_wait(self.job, 0)
        self.assertEqual(answer, {"job": self.job, "delivery": 1, "state": "failed", "failure": "unknown",
                                  "log": "\n".join(f"line {i}" for i in range(5, 25))})
        self.assertFalse(self.status_file().exists())
        self.assertEqual(self.app.judge_state(self.job), "none")
        with self.assertRaisesRegex(LightjobError, f"delivery 1 of job {self.job} is not being judged"):
            self.app.judge_wait(self.job, 0)

    def test_a_stale_heartbeat_has_failed_and_a_fresh_one_runs(self):
        write_status(self.status_file(), {"started": time.time(), "pid": 0, "heartbeat": time.time() - 61})
        self.assertEqual(self.app.judge_state(self.job), "failed")
        write_status(self.status_file(), {"started": time.time() - 100, "pid": 0, "heartbeat": time.time() - 50})
        self.assertEqual(self.app.judge_state(self.job), "running")
        answer = self.app.judge_wait(self.job, 0)
        self.assertEqual(answer["state"], "judging")
        self.assertGreaterEqual(answer["seconds"], 100)
        self.assertEqual(self.app.judging(self.app.store.load_job(self.job))["delivery"], 1)
        write_status(self.status_file(), {"started": time.time() - 59, "pid": 0})
        self.assertEqual(self.app.judge_state(self.job), "running")

    def test_a_recorded_exit_code_is_the_failure(self):
        write_status(self.status_file(), {"started": time.time(), "pid": 0, "heartbeat": time.time(), "exit_code": 3})
        self.assertEqual(self.app.judge_state(self.job), "failed")
        self.assertIsNone(self.app.judging(self.app.store.load_job(self.job)))
        self.assertEqual(self.app.judge_wait(self.job, 0), {"job": self.job, "delivery": 1, "state": "failed",
                                                             "failure": 3, "log": ""})

    def test_an_unreadable_status_file_has_failed(self):
        self.status_file().write_text("{", encoding="utf-8")
        self.write_log(2)
        answer = self.app.judge_wait(self.job, 0)
        self.assertEqual((answer["failure"], answer["log"]), ("unknown", "line 0\nline 1"))

    def test_a_report_wins_over_the_status_file(self):
        write_status(self.status_file(), {"started": time.time(), "pid": 0})
        report = self.app.store.report_path(self.job, 1)
        report.parent.mkdir()
        report.write_text('{"passed": true}', encoding="utf-8")
        self.assertEqual(self.app.judge_state(self.job), "judged")
        self.assertIsNone(self.app.judging(self.app.store.load_job(self.job)))
        self.assertEqual(self.app.judge_wait(self.job, 0), {"passed": True, "path": str(report)})

    def test_no_delivery_means_no_judging(self):
        job = self.app.store.load_job(self.job)
        self.assertIsNone(self.app.judging({**job, "deliveries": []}))


class WaitTests(BackgroundCase):
    def test_wait_outside_zero_to_110_is_refused(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        for value in (-1, 111, True, 1.5, "5"):
            with self.subTest(wait=value):
                error, text = self.call("job_judge", wait=value)
                self.assertTrue(error)
                self.assertEqual(text, f"wait must be a whole number of seconds from 0 to 110, got {value!r}")
        self.assertFalse(self.status_file().parent.exists())
        self.assertEqual(Lightjob.wait_seconds(0), 0)
        self.assertEqual(Lightjob.wait_seconds(110), 110)

    def test_the_heartbeat_and_staleness_seconds(self):
        self.assertEqual(inspect.signature(Lightjob.run_judging).parameters["seconds"].default, 5)
        self.assertEqual(self.app.stale_seconds, 60)

    def test_the_schema_lists_wait(self):
        schema = TOOL_NAMES["job_judge"]["inputSchema"]["properties"]["wait"]
        self.assertEqual((schema["type"], schema["minimum"], schema["maximum"]), ("integer", 0, 110))

    def test_answers_with_state_pass_through(self):
        answer = {"job": "1", "delivery": 2, "state": "failed", "failure": 1, "log": "x"}
        self.assertIs(judge_answer(answer), answer)
        self.assertEqual(evidence_images(answer), [])

    def test_the_readme_row_mentions_wait_and_judging(self):
        row = next(line for line in README.read_text(encoding="utf-8").splitlines()
                   if line.startswith("| `job_judge` |"))
        self.assertIn("`wait`", row)
        self.assertIn("`judging`", row)


class StatusFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.path = Path(self.tmp.name) / "1.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_status_file_read_mid_write_is_retried(self):
        self.path.write_text("", encoding="utf-8")
        pauses = []

        def pause(seconds):
            pauses.append(seconds)
            if len(pauses) == 6:
                write_status(self.path, {"started": 1})

        own = private_copy(jobs)
        own.time = SimpleNamespace(monotonic=lambda: sum(pauses), sleep=pause)
        self.assertEqual(own.read_status(self.path), {"started": 1})
        self.assertEqual(pauses, [0.05] * 6)

    def test_retrying_stops_after_one_second(self):
        self.path.write_text("{", encoding="utf-8")
        start = time.monotonic()
        self.assertEqual(read_status(self.path), {})
        self.assertGreaterEqual(time.monotonic() - start, 1.0)
        start = time.monotonic()
        self.assertEqual(read_status(self.path, 0.2), {})
        self.assertLess(time.monotonic() - start, 0.9)

    def test_a_missing_status_file_is_none_and_never_created(self):
        self.assertIsNone(read_status(self.path))
        update_status(self.path, heartbeat=1)
        self.assertFalse(self.path.exists())
        write_status(self.path, {"started": 1, "pid": 2})
        update_status(self.path, heartbeat=3)
        self.assertEqual(read_json(self.path), {"started": 1, "pid": 2, "heartbeat": 3})


if __name__ == "__main__":
    unittest.main()
