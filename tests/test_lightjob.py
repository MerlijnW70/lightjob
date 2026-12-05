import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path

from lightjob.jobs import Lightjob
from lightjob.judge import deviation_lines, glob_regex, outside_scope, shortcut_hits
from lightjob.store import LightjobError

ROOT = Path(__file__).resolve().parents[1]
GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "Test Author",
    "GIT_AUTHOR_EMAIL": "author@example.invalid",
    "GIT_COMMITTER_NAME": "Test Author",
    "GIT_COMMITTER_EMAIL": "author@example.invalid",
}
GATE_ANSWER = (
    "python -c \"import sys; sys.path.insert(0, 'src'); import app; "
    "sys.exit(0 if app.answer() == 42 else 1)\""
)
FENCE = "```"


def make_spec(gate_lines):
    return "\n".join([
        "# Answer job",
        "",
        "Make answer() return 42.",
        "",
        FENCE + "lightjob-scope",
        "src/**",
        FENCE,
        "",
        FENCE + "lightjob-gate",
        *gate_lines,
        FENCE,
        "",
    ])


def git(args, cwd):
    proc = subprocess.run(["git", *args], cwd=cwd, env=GIT_ENV, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True)
    if proc.returncode != 0:
        raise AssertionError(f"git {args} failed: {proc.stderr}")
    return proc.stdout.strip()


class JobCase(unittest.TestCase):
    """Builds a throwaway repository with a spec, a state directory and a worker per test."""

    gate_lines = [GATE_ANSWER]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.base = Path(self.tmp.name)
        self.repo = self.base / "origin"
        self.repo.mkdir()
        git(["init", "--quiet"], self.repo)
        (self.repo / "docs").mkdir()
        (self.repo / "docs" / "spec.md").write_text(make_spec(self.gate_lines), encoding="utf-8")
        (self.repo / "src").mkdir()
        (self.repo / "src" / "app.py").write_text("def answer():\n    return 0\n", encoding="utf-8")
        (self.repo / "README.md").write_text("origin\n", encoding="utf-8")
        git(["add", "-A"], self.repo)
        git(["commit", "--quiet", "-m", "base"], self.repo)
        self.commit = git(["rev-parse", "HEAD"], self.repo)
        self.app = Lightjob(self.base / "state")
        self.job = self.app.post("docs/spec.md", str(self.repo), self.commit, 10, "answer")["id"]
        self.rounds = 0

    def tearDown(self):
        self.tmp.cleanup()

    def delivery(self, files, notes="# Notes\n\nBuilt answer().\n", extra_commit=None):
        """Clone the repo as a worker, commit files, and write a delivery directory."""
        self.rounds += 1
        worker = self.base / f"worker{self.rounds}"
        git(["clone", "--quiet", str(self.repo), str(worker)], self.base)
        for name, text in files.items():
            path = worker / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        git(["add", "-A"], worker)
        git(["commit", "--quiet", "-m", f"round {self.rounds}"], worker)
        base = self.commit
        if extra_commit:
            base = git(["rev-parse", "HEAD"], worker)
            for name, text in extra_commit.items():
                (worker / name).write_text(text, encoding="utf-8")
            git(["commit", "--quiet", "-am", "on top"], worker)
        out = self.base / f"delivery{self.rounds}"
        git(["format-patch", "--quiet", f"{base}..HEAD", "-o", str(out / "patches")], worker)
        (out / "notes.md").write_text(notes, encoding="utf-8")
        (out / "gate.log").write_text("worker log\n", encoding="utf-8")
        return str(out)

    def good_files(self):
        return {"src/app.py": "def answer():\n    return 42\n"}


class LoopTests(JobCase):
    def test_clean_delivery_passes_to_payment(self):
        delivered = self.app.deliver(self.job, self.delivery(self.good_files()))["delivery"]
        report = self.app.judge(self.job)
        self.assertTrue(report["checks"]["apply"]["passed"], report["checks"]["apply"])
        self.assertTrue(report["checks"]["scope"]["passed"])
        self.assertEqual(report["checks"]["scope"]["paths"], ["src/app.py"])
        gate = report["checks"]["gate"]
        self.assertTrue(gate["passed"])
        self.assertEqual([c["exit_code"] for c in gate["commands"]], [0])
        self.assertTrue(Path(gate["commands"][0]["log"]).is_file())
        self.assertEqual(report["open_items"], [])
        self.assertEqual(report["delivery_sha256"], delivered["sha256"])
        verdict = self.app.verdict(self.job, True, "", [])["verdict"]
        self.assertEqual(verdict["delivery_sha256"], delivered["sha256"])
        payment = self.app.pay(self.job)
        self.assertEqual(payment["amount"], 10)
        ledger = json.loads((self.base / "state" / "ledger.json").read_text(encoding="utf-8"))
        self.assertEqual(len(ledger["payments"]), 1)
        self.assertEqual(ledger["payments"][0]["delivery_sha256"], delivered["sha256"])
        self.assertEqual(self.app.status()["jobs"][0]["state"], "paid")
        with self.assertRaisesRegex(LightjobError, "already paid"):
            self.app.pay(self.job)

    def test_patch_outside_scope_fails(self):
        files = {**self.good_files(), "README.md": "changed\n"}
        self.app.deliver(self.job, self.delivery(files))
        report = self.app.judge(self.job)
        self.assertFalse(report["checks"]["scope"]["passed"])
        self.assertEqual(report["checks"]["scope"]["outside"], ["README.md"])
        self.assertFalse(report["passed"])
        with self.assertRaisesRegex(LightjobError, "scope"):
            self.app.verdict(self.job, True, "", [])

    def test_failing_gate_command_fails(self):
        self.app.deliver(self.job, self.delivery({"src/app.py": "def answer():\n    return 41\n"}))
        report = self.app.judge(self.job)
        self.assertTrue(report["checks"]["apply"]["passed"])
        self.assertFalse(report["checks"]["gate"]["passed"])
        self.assertEqual(report["checks"]["gate"]["commands"][0]["exit_code"], 1)
        with self.assertRaisesRegex(LightjobError, "gate"):
            self.app.verdict(self.job, True, "", [])
        with self.assertRaisesRegex(LightjobError, "non-empty reason"):
            self.app.verdict(self.job, False, "  ", [])
        self.app.verdict(self.job, False, "answer() returns 41", [])
        status = self.app.status(self.job)
        self.assertEqual(status["state"], "failed")
        self.assertEqual(status["last_fail_reason"], "answer() returns 41")

    def test_patch_that_does_not_apply_fails(self):
        dir_ = self.delivery({"src/app.py": "def answer():\n    return 7\n"},
                             extra_commit={"src/app.py": "def answer():\n    return 42\n"})
        self.app.deliver(self.job, dir_)
        report = self.app.judge(self.job)
        self.assertFalse(report["checks"]["apply"]["passed"])
        self.assertFalse(report["checks"]["scope"]["passed"])
        self.assertFalse(report["checks"]["gate"]["passed"])
        self.assertEqual(report["checks"]["gate"]["commands"], [])

    def test_shortcuts_become_open_items_and_gate_a_pass(self):
        files = {
            "src/app.py": "def answer():\n    # TODO tidy this\n    return 42\n",
            "src/lib.rs": "#[ignore]\nfn slow() {}\n",
        }
        self.app.deliver(self.job, self.delivery(files))
        report = self.app.judge(self.job)
        self.assertTrue(report["passed"])
        items = {(i["file"], i["line"]): i for i in report["open_items"]}
        self.assertEqual(sorted(items), [("src/app.py", 2), ("src/lib.rs", 1)])
        self.assertIn("TODO", items[("src/app.py", 2)]["markers"])
        self.assertEqual(items[("src/lib.rs", 1)]["text"], "#[ignore]")
        ids = [i["id"] for i in report["open_items"]]

        with self.assertRaisesRegex(LightjobError, "without an answer"):
            self.app.verdict(self.job, True, "", [{"id": ids[0], "accept": True, "why": "harmless"}])
        rejected = [{"id": ids[0], "accept": True, "why": "harmless"},
                    {"id": ids[1], "accept": False, "why": "an ignored test is a skipped test"}]
        with self.assertRaisesRegex(LightjobError, "not accepted"):
            self.app.verdict(self.job, True, "", rejected)
        with self.assertRaisesRegex(LightjobError, "why must be a non-empty string"):
            self.app.verdict(self.job, True, "", [{"id": ids[0], "accept": True, "why": ""}])
        with self.assertRaisesRegex(LightjobError, "not in the report"):
            self.app.verdict(self.job, True, "", [{"id": "item-99", "accept": True, "why": "x"}])
        accepted = [{"id": i, "accept": True, "why": "reviewed"} for i in ids]
        self.app.verdict(self.job, True, "", accepted)
        self.assertEqual(self.app.pay(self.job)["amount"], 10)

    def test_deviations_become_open_items(self):
        notes = "# Notes\n\n## Deviations\n\n- no retry\n- no colour\n\n## Gate\n\nall green\n"
        self.app.deliver(self.job, self.delivery(self.good_files(), notes=notes))
        report = self.app.judge(self.job)
        deviations = [i["text"] for i in report["open_items"] if i["kind"] == "deviation"]
        self.assertEqual(deviations, ["- no retry", "- no colour"])

    def test_pay_refused_before_pass_and_for_older_delivery(self):
        with self.assertRaisesRegex(LightjobError, "no delivery"):
            self.app.pay(self.job)
        self.app.deliver(self.job, self.delivery(self.good_files()))
        with self.assertRaisesRegex(LightjobError, "no passing verdict"):
            self.app.pay(self.job)
        self.app.judge(self.job)
        with self.assertRaisesRegex(LightjobError, "no passing verdict"):
            self.app.pay(self.job)
        self.app.verdict(self.job, True, "", [])
        self.app.deliver(self.job, self.delivery(self.good_files()))
        with self.assertRaisesRegex(LightjobError, "latest delivery 2"):
            self.app.pay(self.job)
        self.assertEqual(self.app.status()["jobs"][0]["rounds"], 2)

    def test_spec_changed_after_posting_is_refused(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        spec = self.repo / "docs" / "spec.md"
        spec.write_text(spec.read_text(encoding="utf-8") + "\nOne more requirement.\n", encoding="utf-8")
        with self.assertRaisesRegex(LightjobError, "sha256 mismatch"):
            self.app.judge(self.job)

    def test_altered_delivery_is_refused(self):
        tar = Path(self.app.deliver(self.job, self.delivery(self.good_files()))["delivery"]["tar"])
        with tarfile.open(tar, "a") as archive:
            extra = self.base / "extra.patch"
            extra.write_text("", encoding="utf-8")
            archive.add(extra, arcname="patches/9999-extra.patch")
        with self.assertRaisesRegex(LightjobError, "altered"):
            self.app.judge(self.job)

    def test_post_refuses_bad_input(self):
        with self.assertRaisesRegex(LightjobError, "does not exist"):
            self.app.post("docs/spec.md", str(self.repo), "f" * 40, 1, "x")
        with self.assertRaisesRegex(LightjobError, "positive number"):
            self.app.post("docs/spec.md", str(self.repo), self.commit, 0, "x")
        (self.repo / "docs" / "spec.md").write_text("changed\n", encoding="utf-8")
        with self.assertRaisesRegex(LightjobError, "differs from its version in commit"):
            self.app.post("docs/spec.md", str(self.repo), self.commit, 1, "x")


class TimeoutTests(JobCase):
    gate_lines = ["timeout: 3", "python -c \"import time; time.sleep(60)\""]

    def test_gate_command_is_killed_at_the_time_limit(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        start = time.monotonic()
        report = self.app.judge(self.job)
        self.assertLess(time.monotonic() - start, 50)
        command = report["checks"]["gate"]["commands"][0]
        self.assertTrue(command["timed_out"])
        self.assertIsNone(command["exit_code"])
        self.assertFalse(report["checks"]["gate"]["passed"])


class UnitTests(unittest.TestCase):
    def test_globs(self):
        self.assertTrue(glob_regex("lightjob/**").match("lightjob/a/b.py"))
        self.assertTrue(glob_regex("README.md").match("README.md"))
        self.assertFalse(glob_regex("README.md").match("docs/README.md"))
        self.assertFalse(glob_regex("src/*.py").match("src/a/b.py"))
        self.assertTrue(glob_regex("**/*.py").match("a.py"))
        self.assertEqual(outside_scope(["src/a", "x/b"], ["src/**"]), ["x/b"])

    def test_skip_wording_counts_only_near_test_code(self):
        diff = "\n".join([
            "+++ b/tests/test_a.py",
            "@@ -0,0 +1,2 @@",
            "+@unittest.skip('slow')",
            "+def test_a(): pass",
            "+++ b/src/net.py",
            "@@ -0,0 +1 @@",
            "+skip_blank_lines = True",
        ])
        hits = shortcut_hits(diff)
        self.assertEqual([(h["file"], h["line"]) for h in hits], [("tests/test_a.py", 1)])

    def test_deviation_lines_stop_at_next_heading(self):
        self.assertEqual(deviation_lines("## Deviations\nA\n\n## Next\nB\n"), ["A"])
        self.assertEqual(deviation_lines("# Notes\nnothing\n"), [])


class McpTests(unittest.TestCase):
    def test_initialize_list_and_call_over_stdio(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as state:
            proc = subprocess.Popen([sys.executable, "-m", "lightjob", "--dir", state], cwd=ROOT,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                def send(message):
                    proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
                    proc.stdin.flush()

                def ask(message):
                    send(message)
                    return json.loads(proc.stdout.readline())

                init = ask({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "test", "version": "0"}}})
                self.assertEqual(init["id"], 1)
                self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
                self.assertIn("tools", init["result"]["capabilities"])
                send({"jsonrpc": "2.0", "method": "notifications/initialized"})
                listed = ask({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
                names = sorted(t["name"] for t in listed["result"]["tools"])
                self.assertEqual(names, ["job_deliver", "job_judge", "job_pay", "job_post",
                                         "job_status", "job_verdict"])
                called = ask({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                              "params": {"name": "job_status", "arguments": {}}})
                self.assertFalse(called["result"]["isError"])
                self.assertEqual(json.loads(called["result"]["content"][0]["text"]), {"jobs": []})
                missing = ask({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                               "params": {"name": "job_pay", "arguments": {"job": "7"}}})
                self.assertTrue(missing["result"]["isError"])
                self.assertIn("job_status", missing["result"]["content"][0]["text"])
                unknown = ask({"jsonrpc": "2.0", "id": 5, "method": "nope"})
                self.assertEqual(unknown["error"]["code"], -32601)
            finally:
                proc.stdin.close()
                proc.wait(timeout=30)
                proc.stdout.close()
                proc.stderr.close()
            self.assertEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
