import ast
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import tokenize
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lightjob.jobs import Lightjob
from lightjob.judge import (block_comment_after, check_brief, comment_hits, deviation_lines, deviation_refs, glob_regex, outside_scope,
                            parse_brief, parse_env, parse_examples, parse_spec, retried, shortcut_hits,
                            undo_failed)
from lightjob.store import LightjobError, sha256_bytes

SUITES = []
LOCK = threading.Lock()
SLOTS = threading.BoundedSemaphore(16)


class Recorder(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.events = []

    def addSuccess(self, test):
        self.events.append(("addSuccess", test))

    def addError(self, test, err):
        self.events.append(("addError", test, err))

    def addFailure(self, test, err):
        self.events.append(("addFailure", test, err))

    def addSkip(self, test, reason):
        self.events.append(("addSkip", test, reason))

    def addExpectedFailure(self, test, err):
        self.events.append(("addExpectedFailure", test, err))

    def addUnexpectedSuccess(self, test):
        self.events.append(("addUnexpectedSuccess", test))

    def addSubTest(self, test, subtest, err):
        self.events.append(("addSubTest", test, subtest, err))


class Run:
    def __init__(self, test):
        self.test = test
        self.recorder = Recorder()
        self.thread = threading.Thread(target=self.work, daemon=True)

    def work(self):
        if getattr(self.test, "start_first", False):
            unittest.TestSuite([self.test]).run(self.recorder)
            return
        with SLOTS:
            unittest.TestSuite([self.test]).run(self.recorder)

    def replay(self, result):
        self.thread.join()
        result.startTest(self.test)
        for name, *args in self.recorder.events:
            getattr(result, name)(*args)
        result.stopTest(self.test)


def tests_of(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from tests_of(test)
        else:
            yield test


class ParallelSuite(unittest.TestSuite):
    def __init__(self, tests):
        super().__init__(tests)
        self.runs = [Run(test) for test in tests]

    def start(self):
        for run in self.runs:
            if run.thread.ident is None:
                run.thread.start()

    def run(self, result, debug=False):
        with LOCK:
            for suite in SUITES:
                suite.start()
        for run in self.runs:
            run.replay(result)
        return result


def load_tests(loader, tests, pattern):
    suite = ParallelSuite(list(tests_of(tests)))
    with LOCK:
        SUITES.append(suite)
    return suite


def write_git_config(path):
    autocrlf = subprocess.run(["git", "config", "--global", "--includes", "--get", "core.autocrlf"],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)
    text = "[user]\n\tuseConfigOnly = true\n"
    if autocrlf.returncode == 0:
        text += f"[core]\n\tautocrlf = {autocrlf.stdout.strip()}\n"
    path.write_text(text, encoding="utf-8")
    return str(path)


ROOT = Path(__file__).resolve().parents[1]
tempfile.tempdir = os.path.realpath(tempfile.gettempdir())
CACHE_ROOT = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["GIT_CONFIG_GLOBAL"] = write_git_config(Path(CACHE_ROOT.name) / "gitconfig")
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


REQUIREMENTS = ("## Requirements", "", "R1: answer() returns 42.", "")


def make_spec(gate_lines, extra=(), requirements=REQUIREMENTS):
    return "\n".join([
        "# Answer job",
        "",
        "Make answer() return 42.",
        "",
        *requirements,
        FENCE + "lightjob-scope",
        "src/**",
        FENCE,
        "",
        FENCE + "lightjob-gate",
        *gate_lines,
        FENCE,
        "",
        *extra,
    ])


def git(args, cwd):
    proc = retried(lambda: subprocess.run(["git", *args], cwd=cwd, env=GIT_ENV, stdin=subprocess.DEVNULL,
                                          capture_output=True, text=True), lambda: undo_failed(args, cwd))
    if proc.returncode != 0:
        raise AssertionError(f"git {args} failed: {proc.stderr}")
    return proc.stdout.strip()


def name_owner(repo):
    with open(repo / ".git" / "config", "a", encoding="utf-8") as config:
        config.write("[user]\n\tname = Repo Owner\n\temail = owner@example.invalid\n")


def private_copy(module):
    copy = importlib.util.module_from_spec(module.__spec__)
    module.__spec__.loader.exec_module(copy)
    return copy


CACHE = {}
CACHE_LOCKS = {}
CACHE_LOCK = threading.Lock()


def cached(key, build):
    with CACHE_LOCK:
        lock = CACHE_LOCKS.setdefault(key, threading.Lock())
    with lock:
        if key not in CACHE:
            folder = Path(tempfile.mkdtemp(dir=CACHE_ROOT.name))
            CACHE[key] = folder, build(folder)
        return CACHE[key]


def build_template(folder, spec, extra):
    repo = folder / "origin"
    repo.mkdir(parents=True)
    git(["init", "--quiet"], repo)
    (repo / "docs").mkdir()
    (repo / "docs" / "spec.md").write_text(spec, encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("def answer():\n    return 0\n", encoding="utf-8")
    (repo / "README.md").write_text("origin\n", encoding="utf-8")
    git(["add", "-A"], repo)
    git(["commit", "--quiet", "-m", "base"], repo)
    commit = git(["rev-parse", "HEAD"], repo)
    job = Lightjob(folder / "state").post("docs/spec.md", str(repo), commit, 10, "answer")["id"]
    if extra:
        for name, text in extra:
            (repo / name).write_text(text, encoding="utf-8")
        git(["add", "-A"], repo)
        git(["commit", "--quiet", "-m", "context files"], repo)
    return commit, git(["rev-parse", "HEAD"], repo), job


def head_of(repo):
    head = (repo / ".git" / "HEAD").read_text(encoding="utf-8").strip()
    return (repo / ".git" / head[5:]).read_text(encoding="utf-8").strip() if head.startswith("ref: ") else head


def build_delivery(folder, repo, commit, files, notes, extra_commit):
    worker = folder / "worker"
    git(["clone", "--quiet", str(repo), str(worker)], folder.parent)
    for name, text in files:
        path = worker / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(["add", "-A"], worker)
    git(["commit", "--quiet", "-m", "round"], worker)
    base = commit
    if extra_commit:
        base = git(["rev-parse", "HEAD"], worker)
        for name, text in extra_commit:
            (worker / name).write_text(text, encoding="utf-8")
        git(["commit", "--quiet", "-am", "on top"], worker)
    out = folder / "delivery"
    git(["format-patch", "--quiet", f"{base}..HEAD", "-o", str(out / "patches")], worker)
    (out / "notes.md").write_text(notes, encoding="utf-8")
    (out / "gate.log").write_text("worker log\n", encoding="utf-8")
    return str(out)


class JobCase(unittest.TestCase):
    gate_lines = [GATE_ANSWER]
    extra_files = ()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.base = Path(self.tmp.name)
        self.repo = self.base / "origin"
        spec = self.spec_text()
        folder, (self.commit, self.head, self.job) = cached(
            ("template", spec, self.extra_files), lambda path: build_template(path, spec, self.extra_files))
        shutil.copytree(folder / "origin", self.repo)
        self.app = Lightjob(self.base / "state")
        job = Lightjob(folder / "state").store.load_job(self.job)
        repo = self.repo.resolve()
        self.app.store.save_job({**job, "repo": str(repo),
                                 "spec": {**job["spec"], "path": str(repo / job["spec"]["rel"])}})
        self.rounds = 0

    def tearDown(self):
        self.tmp.cleanup()

    def spec_text(self):
        return make_spec(self.gate_lines)

    def delivery(self, files, notes="# Notes\n\nBuilt answer().\n", extra_commit=None):
        self.rounds += 1
        key = ("delivery", head_of(self.repo), self.commit, tuple(files.items()), notes,
               tuple((extra_commit or {}).items()))
        return cached(key, lambda folder: build_delivery(folder, self.repo, self.commit, key[3], notes, key[5]))[1]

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
        items = {(i["kind"], i["file"], i["line"]): i for i in report["open_items"]}
        self.assertEqual(sorted(items), [("comment", "src/app.py", 2), ("shortcut", "src/app.py", 2),
                                         ("shortcut", "src/lib.rs", 1)])
        self.assertIn("TODO", items[("shortcut", "src/app.py", 2)]["markers"])
        self.assertEqual(items[("shortcut", "src/lib.rs", 1)]["text"], "#[ignore]")
        ids = [i["id"] for i in report["open_items"]]
        ignored = items[("shortcut", "src/lib.rs", 1)]["id"]

        with self.assertRaisesRegex(LightjobError, "without an answer"):
            self.app.verdict(self.job, True, "", [{"id": ids[0], "accept": True, "why": "harmless"}])
        rejected = [{"id": i, "accept": i != ignored, "why": "an ignored test is a skipped test"} for i in ids]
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
    start_first = True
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


class WarmTests(JobCase):
    gate_lines = ["warm: true", "keep: target/", GATE_ANSWER]

    def test_second_run_reuses_the_clone_and_keeps_only_kept_paths(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        first = self.app.judge(self.job)
        self.assertTrue(first["passed"], first["checks"])
        self.assertEqual(first["clone"]["mode"], "warm")
        self.assertFalse(first["clone"]["reused"])
        self.assertEqual(first["clone"]["reset"], [])
        clone = Path(first["clone"]["path"])
        self.assertEqual(clone, self.base / "state" / "jobs" / self.job / "warm" / "clone")
        (clone / "target").mkdir()
        (clone / "target" / "build.bin").write_text("built\n", encoding="utf-8")
        (clone / "stray.txt").write_text("left over\n", encoding="utf-8")

        self.app.deliver(self.job, self.delivery(self.good_files()))
        second = self.app.judge(self.job)
        self.assertTrue(second["passed"], second["checks"])
        self.assertEqual(second["clone"]["mode"], "warm")
        self.assertTrue(second["clone"]["reused"])
        self.assertEqual(Path(second["clone"]["path"]), clone)
        commands = [step["command"] for step in second["clone"]["reset"]]
        self.assertEqual(commands, [
            "git am --abort",
            f"git checkout --quiet --force --detach {self.commit}",
            "git clean -ffdx --quiet -e target/",
        ])
        self.assertNotEqual(second["clone"]["reset"][0]["exit_code"], 0)
        self.assertEqual([step["exit_code"] for step in second["clone"]["reset"][1:]], [0, 0])
        self.assertTrue((clone / "target" / "build.bin").is_file())
        self.assertFalse((clone / "stray.txt").exists())
        self.assertEqual(second["checks"]["scope"]["paths"], ["src/app.py"])

    def test_good_delivery_applies_after_a_failed_patch_in_the_same_clone(self):
        broken = self.delivery({"src/app.py": "def answer():\n    return 7\n"},
                               extra_commit={"src/app.py": "def answer():\n    return 42\n"})
        self.app.deliver(self.job, broken)
        first = self.app.judge(self.job)
        self.assertFalse(first["checks"]["apply"]["passed"])
        self.app.verdict(self.job, False, "the patch does not apply", [])

        self.app.deliver(self.job, self.delivery(self.good_files()))
        second = self.app.judge(self.job)
        self.assertTrue(second["clone"]["reused"])
        self.assertTrue(second["checks"]["apply"]["passed"], second["checks"]["apply"])
        self.assertTrue(second["passed"], second["checks"])
        self.assertEqual(second["checks"]["scope"]["paths"], ["src/app.py"])


class FreshTests(JobCase):
    def test_without_warm_every_run_uses_a_fresh_clone(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        first = self.app.judge(self.job)
        self.app.deliver(self.job, self.delivery(self.good_files()))
        second = self.app.judge(self.job)
        for report in (first, second):
            self.assertEqual(report["clone"]["mode"], "fresh")
            self.assertFalse(report["clone"]["reused"])
            self.assertEqual(report["clone"]["reset"], [])
        self.assertNotEqual(first["clone"]["path"], second["clone"]["path"])
        self.assertFalse((self.base / "state" / "jobs" / self.job / "warm").exists())


class EnvTests(JobCase):
    gate_lines = [
        "python -c \"import os, sys; sys.exit(0 if os.environ.get('LJ_FLAG') == 'on=1' else 1)\"",
    ]

    def spec_text(self):
        return make_spec(self.gate_lines, [FENCE + "lightjob-env", "LJ_FLAG=on=1", "LJ_EMPTY=", FENCE, ""])

    def test_env_variable_is_seen_by_a_gate_command(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        report = self.app.judge(self.job)
        self.assertTrue(report["checks"]["gate"]["passed"], report["checks"]["gate"])
        self.assertEqual(report["checks"]["gate"]["env"], ["LJ_EMPTY", "LJ_FLAG"])


class MalformedEnvTests(JobCase):
    def setUp(self):
        super().setUp()
        text = make_spec(self.gate_lines, [FENCE + "lightjob-env", "GOOD=1", "not a pair", FENCE, ""])
        (self.repo / "docs" / "spec.md").write_bytes(text.encode("utf-8"))
        git(["commit", "--quiet", "-am", "malformed"], self.repo)
        self.commit = head_of(self.repo)
        job = self.app.store.load_job(self.job)
        sha = sha256_bytes(text.encode("utf-8"))
        spec = {**job["spec"], "sha256": sha, "commit_sha256": sha}
        self.app.store.save_job({**job, "commit": self.commit, "spec": spec,
                                 "versions": [{**spec, "commit": self.commit, "pinned": job["created"]}]})

    def test_malformed_env_line_is_refused(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        with self.assertRaisesRegex(LightjobError, "lightjob-env line 'not a pair' is malformed"):
            self.app.judge(self.job)
        self.assertEqual(self.app.status(self.job)["state"], "delivered")


class SiblingTests(JobCase):
    def spec_text(self):
        self.sibling = self.base / "simdr"
        self.sibling.mkdir()
        git(["init", "--quiet"], self.sibling)
        (self.sibling / "version.txt").write_text("one\n", encoding="utf-8")
        git(["add", "-A"], self.sibling)
        git(["commit", "--quiet", "-m", "one"], self.sibling)
        self.sibling_commit = git(["rev-parse", "HEAD"], self.sibling)
        (self.sibling / "version.txt").write_text("two\n", encoding="utf-8")
        git(["commit", "--quiet", "-am", "two"], self.sibling)
        check = ("python -c \"import sys; "
                 "sys.exit(0 if open('../simdr/version.txt').read().strip() == 'one' else 1)\"")
        lines = ["warm: true", f"sibling: simdr={self.sibling.as_posix()}@{self.sibling_commit[:10]}",
                 GATE_ANSWER, check]
        return make_spec(lines)

    def test_sibling_is_cloned_next_to_the_clone_at_its_commit(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        first = self.app.judge(self.job)
        self.assertTrue(first["passed"], first["checks"])
        self.assertEqual(len(first["siblings"]), 1)
        record = first["siblings"][0]
        self.assertEqual(record["name"], "simdr")
        self.assertEqual(record["commit"], self.sibling_commit)
        self.assertTrue(record["cloned"])
        clone = Path(first["clone"]["path"])
        self.assertEqual(Path(record["path"]), clone.parent / "simdr")
        self.assertEqual(git(["rev-parse", "HEAD"], clone.parent / "simdr"), self.sibling_commit)

        self.app.deliver(self.job, self.delivery(self.good_files()))
        second = self.app.judge(self.job)
        self.assertTrue(second["passed"], second["checks"])
        self.assertFalse(second["siblings"][0]["cloned"])
        self.assertEqual(second["siblings"][0]["commit"], self.sibling_commit)


COMMENTED_FILES = {
    "src/app.py": "def answer():\n    # note\n    return 42\n",
    "src/lib.rs": "fn a() {}\n// note\n",
    "src/doc.py": "\"\"\"Module.\"\"\"\n\n\ndef f():\n    \"\"\"Doc.\"\"\"\n    return 1\n",
    "src/mark.py": "MARK = \"#\"\nURL = \"http://example.invalid/a\"\n",
}


class CommentTests(JobCase):
    def test_comments_and_docstrings_become_open_items(self):
        self.app.deliver(self.job, self.delivery(COMMENTED_FILES))
        report = self.app.judge(self.job)
        self.assertTrue(report["passed"])
        found = [(i["kind"], i["file"], i["line"], i["text"], i["markers"]) for i in report["open_items"]]
        self.assertEqual(sorted(found), [
            ("comment", "src/app.py", 2, "# note", ["comment"]),
            ("comment", "src/doc.py", 1, "\"\"\"Module.\"\"\"", ["docstring"]),
            ("comment", "src/doc.py", 5, "\"\"\"Doc.\"\"\"", ["docstring"]),
            ("comment", "src/lib.rs", 2, "// note", ["comment"]),
        ])


class StarCommentTests(JobCase):
    def test_deref_is_no_comment_and_a_star_in_a_block_is(self):
        files = {"src/lib.rs": "fn f(slot: &mut i32) {\n    *slot = 1;\n    /* block\n     * note\n     */\n}\n"}
        self.app.deliver(self.job, self.delivery(files))
        report = self.app.judge(self.job)
        found = [(i["kind"], i["file"], i["line"], i["text"]) for i in report["open_items"]]
        self.assertEqual(found, [("comment", "src/lib.rs", 3, "/* block"), ("comment", "src/lib.rs", 4, "* note"),
                                 ("comment", "src/lib.rs", 5, "*/")])


class CommentsAllowedTests(JobCase):
    gate_lines = ["comments: allowed", GATE_ANSWER]

    def test_comments_allowed_gives_no_comment_item(self):
        self.app.deliver(self.job, self.delivery(COMMENTED_FILES))
        report = self.app.judge(self.job)
        self.assertTrue(report["passed"])
        self.assertEqual(report["open_items"], [])


class NoDeviationTests(JobCase):
    def test_none_gives_no_item_while_a_real_deviation_does(self):
        notes = "# Notes\n\n## Deviations\n\nNone.\n"
        self.app.deliver(self.job, self.delivery(self.good_files(), notes=notes))
        self.assertEqual(self.app.judge(self.job)["open_items"], [])
        notes = "# Notes\n\n## Deviations\n\nChanged X.\n"
        self.app.deliver(self.job, self.delivery(self.good_files(), notes=notes))
        items = self.app.judge(self.job)["open_items"]
        self.assertEqual([(i["kind"], i["text"]) for i in items], [("deviation", "Changed X.")])


class CloseTests(JobCase):
    def closed_job(self):
        self.app.close(self.job, "  no longer needed  ")
        return f"job {self.job} is closed: no longer needed"

    def test_close_records_the_reason_and_time_and_returns_the_summary(self):
        before = datetime.now(timezone.utc).replace(microsecond=0)
        summary = self.app.close(self.job, "  no longer needed  ")
        after = datetime.now(timezone.utc)
        self.assertEqual(summary, {"id": self.job, "title": "answer", "state": "closed", "rounds": 0, "bounty": 10,
                                   "freed_bytes": 0})
        closed = self.app.store.load_job(self.job)["closed"]
        self.assertEqual(sorted(closed), ["closed", "reason"])
        self.assertEqual(closed["reason"], "no longer needed")
        when = datetime.fromisoformat(closed["closed"])
        self.assertEqual(when.utcoffset(), timedelta(0))
        self.assertTrue(before <= when <= after)

    def test_close_needs_a_reason(self):
        for reason in ("", "   ", None, 3):
            with self.assertRaisesRegex(LightjobError, "reason must be a non-empty string"):
                self.app.close(self.job, reason)
        self.assertNotIn("closed", self.app.store.load_job(self.job))

    def test_close_is_refused_for_a_closed_job(self):
        self.closed_job()
        with self.assertRaisesRegex(LightjobError, f"^job {self.job} is closed; "):
            self.app.close(self.job, "again")
        self.assertEqual(self.app.store.load_job(self.job)["closed"]["reason"], "no longer needed")

    def test_close_is_refused_for_a_paid_job(self):
        job = self.app.store.load_job(self.job)
        self.app.store.save_job({**job, "payment": {"amount": 10}})
        with self.assertRaisesRegex(LightjobError, f"^job {self.job} is paid; "):
            self.app.close(self.job, "too late")
        self.assertNotIn("closed", self.app.store.load_job(self.job))

    def test_a_delivered_job_can_be_closed(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        self.assertEqual(self.app.status()["jobs"][0]["state"], "delivered")
        self.assertEqual(self.app.close(self.job, "stop")["state"], "closed")
        self.assertEqual(self.app.status()["jobs"][0]["state"], "closed")

    def test_status_and_brief_show_closed(self):
        self.assertIsNone(self.app.status(self.job)["closed_reason"])
        self.closed_job()
        self.assertEqual(self.app.status()["jobs"][0]["state"], "closed")
        status = self.app.status(self.job)
        self.assertEqual(status["state"], "closed")
        self.assertEqual(status["closed_reason"], "no longer needed")
        self.assertEqual(self.app.brief(self.job)["state"], "closed")

    def test_deliver_is_refused_for_a_closed_job(self):
        message = self.closed_job()
        with self.assertRaisesRegex(LightjobError, f"^{message}$"):
            self.app.deliver(self.job, self.delivery(self.good_files()))
        self.assertEqual(self.app.store.load_job(self.job)["deliveries"], [])

    def test_judge_verdict_and_pay_are_refused_for_a_closed_job(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        message = self.closed_job()
        for call in (lambda: self.app.judge(self.job), lambda: self.app.verdict(self.job, True, "", []),
                     lambda: self.app.pay(self.job)):
            with self.assertRaisesRegex(LightjobError, f"^{message}$"):
                call()
        job = self.app.store.load_job(self.job)
        self.assertEqual(job["verdicts"], [])
        self.assertIsNone(job["payment"])

    def test_gate_is_refused_for_a_closed_job(self):
        message = self.closed_job()
        with self.assertRaisesRegex(LightjobError, f"^{message}$"):
            self.app.gate(self.job, str(self.repo))

    def test_a_job_without_the_closed_field_loads_and_works(self):
        job = self.app.store.load_job(self.job)
        self.assertNotIn("closed", job)
        self.assertEqual(self.app.status()["jobs"][0]["state"], "open")
        self.assertEqual(self.app.brief(self.job)["state"], "open")
        self.assertEqual(self.app.gate(self.job, str(self.repo))["gate"], "full")
        self.app.deliver(self.job, self.delivery(self.good_files()))
        self.assertEqual(self.app.verdict(self.job, False, "not yet", [])["verdict"]["pass"], False)
        self.assertEqual(self.app.status(self.job)["state"], "failed")
        self.assertIsNone(self.app.status(self.job)["closed_reason"])


BRIEF_KEYS = ["job", "title", "state", "repo", "commit", "base", "spec_sha256", "requirements", "edge_cases", "examples",
              "scope", "gate", "env", "rules", "deliver", "rounds"]
FULL_REQUIREMENTS = (
    "## Requirements",
    "",
    "Intro text that is no item.",
    "R1: answer() returns 42.",
    "It stays an int.",
    "",
    "R2: answer() takes no argument.",
    FENCE,
    "R3: inside a fence",
    FENCE,
    "",
    "## Edge cases",
    "",
    "E1: called twice gives 42 twice.",
    "",
    "### Notes",
    "",
    "R4: under another heading",
    "",
    FENCE + "lightjob-examples",
    "answer() => 42",
    "f(a => b) => x => y",
    FENCE,
    "",
)


MUTATION_RULE = (
    "The judge mutates added lines in a language lightjob can mutate and tries at most the `mutants` number of "
    "the gate; each mutant your tests let survive is an open item that blocks a pass until the judge accepts it. "
    "Write tests that fail when any added line changes."
)


class BriefTests(JobCase):
    def spec_text(self):
        return make_spec(self.gate_lines, [FENCE + "lightjob-env", "LJ_FLAG=on", FENCE, ""], FULL_REQUIREMENTS)

    def test_brief_gives_the_work_and_rules_of_the_job(self):
        brief = self.app.brief(self.job)
        self.assertEqual(list(brief), BRIEF_KEYS)
        self.assertEqual(brief["job"], self.job)
        self.assertEqual(brief["title"], "answer")
        self.assertEqual(brief["state"], "open")
        self.assertEqual(brief["commit"], self.commit)
        self.assertEqual(brief["base"], self.commit)
        self.assertEqual(Path(brief["repo"]), self.repo.resolve())
        self.assertEqual(brief["spec_sha256"], self.app.store.load_job(self.job)["spec"]["sha256"])
        self.assertEqual(brief["requirements"], [
            {"id": "R1", "text": "answer() returns 42.\nIt stays an int."},
            {"id": "R2", "text": "answer() takes no argument."},
        ])
        self.assertEqual(brief["edge_cases"], [{"id": "E1", "text": "called twice gives 42 twice."}])
        self.assertEqual(brief["examples"], [{"call": "answer()", "expect": "42"},
                                             {"call": "f(a", "expect": "b) => x => y"}])
        self.assertEqual(brief["scope"], ["src/**"])
        self.assertEqual(brief["gate"]["commands"], [GATE_ANSWER])
        self.assertFalse(brief["gate"]["comments_allowed"])
        self.assertEqual(brief["env"], {"LJ_FLAG": "on"})
        self.assertEqual(brief["gate"]["mutants"], 3)
        self.assertEqual(len(brief["rules"]), 11)
        self.assertIn("English only.", brief["rules"])
        self.assertEqual(brief["rules"][2], "No skipped tests, no special cases for tests, no TODOs.")
        self.assertEqual(brief["rules"][3], MUTATION_RULE)
        self.assertIn(f"git format-patch {self.commit}..HEAD", brief["deliver"]["text"])
        self.assertEqual(brief["deliver"]["patches"], f"git format-patch {self.commit}..HEAD")
        self.assertEqual(sorted(brief["deliver"]["directory"]), ["gate.log", "notes.md", "patches/"])
        self.assertEqual(brief["deliver"]["call"]["tool"], "job_deliver")
        self.assertEqual(brief["deliver"]["call"]["arguments"]["job"], self.job)
        self.assertEqual(brief["rounds"], [])

    def test_rules_are_the_same_for_every_job(self):
        first = self.app.brief(self.job)["rules"]
        other = self.app.post("docs/spec.md", str(self.repo), self.commit, 3, "again")["id"]
        self.assertEqual(self.app.brief(other)["rules"], first)

    def test_rounds_list_every_delivery_oldest_first(self):
        notes = "# Notes\n\n## Deviations\n\nR1: returns 42 as an int\n"
        self.app.deliver(self.job, self.delivery(self.good_files(), notes=notes))
        items = self.app.judge(self.job)["open_items"]
        self.app.verdict(self.job, False, "the deviation is not needed",
                         [{"id": items[0]["id"], "accept": False, "why": "R1 already says it"}])
        self.app.deliver(self.job, self.delivery(self.good_files()))
        self.app.judge(self.job)
        self.app.verdict(self.job, True, "", [])
        self.app.deliver(self.job, self.delivery(self.good_files()))
        rounds = self.app.brief(self.job)["rounds"]
        self.assertEqual([r["delivery"] for r in rounds], [1, 2, 3])
        self.assertEqual([r["verdict"] for r in rounds], ["fail", "pass", None])
        self.assertEqual([r["reason"] for r in rounds], ["the deviation is not needed", "", None])
        self.assertEqual(rounds[0]["rejected"], [{"id": items[0]["id"], "accept": False, "why": "R1 already says it"}])
        self.assertEqual(rounds[0]["accepted"], [])
        self.assertEqual(rounds[1]["accepted"], [])
        self.assertEqual(len(rounds[2]["sha256"]), 64)

    def test_brief_on_an_unknown_job_names_the_job(self):
        with self.assertRaisesRegex(LightjobError, "job 99 does not exist"):
            self.app.brief("99")


class BareBriefTests(JobCase):
    def test_spec_without_edge_cases_or_examples_gives_empty_lists(self):
        brief = self.app.brief(self.job)
        self.assertEqual(brief["requirements"], [{"id": "R1", "text": "answer() returns 42."}])
        self.assertEqual(brief["edge_cases"], [])
        self.assertEqual(brief["examples"], [])


class PostRequirementsTests(JobCase):
    def post_spec(self, text):
        (self.repo / "docs" / "other.md").write_text(text, encoding="utf-8")
        git(["add", "-A"], self.repo)
        git(["commit", "--quiet", "-m", "other spec"], self.repo)
        return self.app.post("docs/other.md", str(self.repo), git(["rev-parse", "HEAD"], self.repo), 1, "other")

    def test_post_refuses_a_spec_without_requirements(self):
        with self.assertRaisesRegex(LightjobError, "no ## Requirements section"):
            self.post_spec(make_spec([GATE_ANSWER], requirements=()))
        fenced = (FENCE, "## Requirements", "R1: inside a fence", FENCE, "")
        with self.assertRaisesRegex(LightjobError, "no ## Requirements section"):
            self.post_spec(make_spec([GATE_ANSWER], requirements=fenced))

    def test_post_refuses_two_items_with_the_same_id(self):
        twice = ("## Requirements", "R1: one", "R2: two", "R1: one again", "")
        with self.assertRaisesRegex(LightjobError, "same id: R1"):
            self.post_spec(make_spec([GATE_ANSWER], requirements=twice))
        edge = ("## Requirements", "R1: one", "## Edge cases", "E2: a", "E2: b", "")
        with self.assertRaisesRegex(LightjobError, "same id: E2"):
            self.post_spec(make_spec([GATE_ANSWER], requirements=edge))

    def test_post_accepts_an_empty_requirements_section(self):
        posted = self.post_spec(make_spec([GATE_ANSWER], requirements=("## Requirements", "")))
        self.assertEqual(self.app.brief(posted["id"])["requirements"], [])


class DeviationRefTests(JobCase):
    def test_deviation_items_carry_refs_and_unreferenced(self):
        notes = ("# Notes\n\n## Deviations\n\n- R3: split at first arrow only\n- used another base\n"
                 "- R2, E1: changed the format\n- none\n")
        self.app.deliver(self.job, self.delivery(self.good_files(), notes=notes))
        items = self.app.judge(self.job)["open_items"]
        found = [(i["text"], i["refs"], i["unreferenced"]) for i in items if i["kind"] == "deviation"]
        self.assertEqual(found, [("- R3: split at first arrow only", ["R3"], False),
                                 ("- used another base", [], True),
                                 ("- R2, E1: changed the format", ["R2", "E1"], False)])

    def test_pass_is_refused_while_a_deviation_names_no_id(self):
        notes = "# Notes\n\n## Deviations\n\nR1: kept 42\nused another base\n"
        self.app.deliver(self.job, self.delivery(self.good_files(), notes=notes))
        items = self.app.judge(self.job)["open_items"]
        accepted = [{"id": i["id"], "accept": True, "why": "fine"} for i in items]
        unreferenced = [i["id"] for i in items if i["unreferenced"]]
        with self.assertRaisesRegex(LightjobError, "name no R or E id: " + unreferenced[0]):
            self.app.verdict(self.job, True, "", accepted)
        self.app.verdict(self.job, False, "name the id of each deviation", accepted)
        notes = "# Notes\n\n## Deviations\n\nR1: kept 42\nE1: used another base\n"
        self.app.deliver(self.job, self.delivery(self.good_files(), notes=notes))
        items = self.app.judge(self.job)["open_items"]
        accepted = [{"id": i["id"], "accept": True, "why": "fine"} for i in items]
        self.assertEqual(self.app.verdict(self.job, True, "", accepted)["verdict"]["pass"], True)


class BriefUnitTests(unittest.TestCase):
    def test_deviation_refs(self):
        self.assertEqual(deviation_refs("R2, E1: changed the format"), ["R2", "E1"])
        self.assertEqual(deviation_refs("R3: split at first arrow only"), ["R3"])
        self.assertEqual(deviation_refs("used another base"), [])
        self.assertEqual(deviation_refs("R12 and R12 again, not PR3 or R4x or r5"), ["R12"])

    def test_examples_split_at_the_first_arrow(self):
        spec = make_spec(["x"], [FENCE + "lightjob-examples", "a => b => c", "  d  =>  e ", FENCE])
        self.assertEqual(parse_examples(spec), [{"call": "a", "expect": "b => c"}, {"call": "d", "expect": "e"}])
        self.assertEqual(parse_examples(make_spec(["x"])), [])
        with self.assertRaisesRegex(LightjobError, "has no ' => '"):
            parse_examples(make_spec(["x"], [FENCE + "lightjob-examples", "a->b", FENCE]))

    def test_items_stop_at_the_next_heading_and_skip_fences(self):
        spec = "\n".join(["# T", "## Requirements", "R1: a", "b", FENCE + "text", "R9: fenced", "c", FENCE, "d",
                          "# Top", "e", "## Requirements", "R2: again", "## Edge cases", "E1: x", "  y  "])
        brief = parse_brief(spec)
        self.assertEqual(brief["requirements"], [{"id": "R1", "text": "a\nb\nd"}, {"id": "R2", "text": "again"}])
        self.assertEqual(brief["edge_cases"], [{"id": "E1", "text": "x\ny"}])
        self.assertEqual(check_brief(spec)["requirements"][1]["id"], "R2")

    def test_own_spec_parses(self):
        brief = check_brief((ROOT / "docs" / "spec-brief.md").read_text(encoding="utf-8"))
        self.assertEqual([i["id"] for i in brief["requirements"]], [f"R{n}" for n in range(1, 10)])
        self.assertEqual([i["id"] for i in brief["edge_cases"]], ["E1", "E2", "E3", "E4"])
        self.assertEqual(len(brief["examples"]), 3)


class UnitTests(unittest.TestCase):
    def test_globs(self):
        self.assertTrue(glob_regex("lightjob/**").match("lightjob/a/b.py"))
        self.assertTrue(glob_regex("README.md").match("README.md"))
        self.assertFalse(glob_regex("README.md").match("docs/README.md"))
        self.assertFalse(glob_regex("src/*.py").match("src/a/b.py"))
        self.assertTrue(glob_regex("**/*.py").match("a.py"))
        self.assertTrue(glob_regex("**/*.py").match("a/b.py"))
        self.assertTrue(glob_regex("a**b").match("axyzb"))
        self.assertFalse(glob_regex("a**b").match("axyzc"))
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

    def test_skip_constructs_are_flagged_and_words_in_names_or_strings_are_not(self):
        flagged = [
            ("tests/test_a.py", "@unittest.skip(\"x\")", ["@unittest.skip"]),
            ("tests/test_a.py", "        self.skipTest(\"x\")", ["self.skipTest("]),
            ("tests/test_a.py", "@pytest.mark.xfail", ["@pytest.mark.xfail"]),
            ("tests/test_a.py", "@unittest.skipIf(slow, \"x\")", ["@unittest.skipIf"]),
            ("tests/test_a.py", "    pytest.xfail(\"x\")", ["pytest.xfail("]),
            ("tests/test_a.py", "    unittest.skipUnless(fast, \"x\")(case)", ["unittest.skipUnless("]),
            ("tests/app.test.js", "it.skip(\"adds\", () => {});", ["it.skip("]),
            ("tests/app_test.go", "\tt.Skip(\"slow\")", ["t.Skip("]),
        ]
        quiet = [
            ("tests/test_a.py", "        self.assertEqual(check[\"skipped_files\"], [])"),
            ("tests/test_a.py", "    disabled = bypass_cache = True"),
            ("tests/test_a.py", "    note = \"self.skipTest(1) and it.skip( are text here\""),
            ("tests/test_a.py", "    def skip(self, step):"),
            ("tests/test_a.py", "    do_skip(1)"),
        ]
        diff = []
        for path, text, _ in flagged:
            diff += [f"+++ b/{path}", "@@ -0,0 +1 @@", "+" + text]
        for path, text in quiet:
            diff += [f"+++ b/{path}", "@@ -0,0 +1 @@", "+" + text]
        hits = shortcut_hits("\n".join(diff))
        self.assertEqual([(h["file"], h["text"], h["markers"]) for h in hits],
                         [(path, text.strip(), markers) for path, text, markers in flagged])

    def test_comment_markers_by_language(self):
        diff = "\n".join([
            "+++ b/src/a.rs",
            "@@ -0,0 +1,6 @@",
            "+// note",
            "+    /// doc",
            "+//! crate",
            "+/* block",
            "+ * more",
            "+let s = \"// not a comment\";",
            "+++ b/src/a.py",
            "@@ -0,0 +1,3 @@",
            "+x = 1  # trailing",
            "+    # note",
            "+y = \"# not a comment\"",
            "+++ b/README.md",
            "@@ -0,0 +1 @@",
            "+# Title",
        ])
        hits = comment_hits(diff)
        self.assertEqual([(h["file"], h["line"]) for h in hits],
                         [("src/a.rs", 1), ("src/a.rs", 2), ("src/a.rs", 3), ("src/a.rs", 4), ("src/a.rs", 5),
                          ("src/a.py", 2)])

    def test_star_lines_count_only_inside_a_block_comment(self):
        diff = "\n".join([
            "+++ b/src/a.rs",
            "@@ -1,3 +1,16 @@",
            " fn f(slot: &mut i32) {",
            "+    *slot = 1;",
            "+    let p = \"/* not a block\";",
            "+    *slot = 2;",
            "+    let q = \"a\\\"/*\";",
            "+    *slot = 3;",
            "+    // /* inside a line comment",
            "+    *slot = 4;",
            "+    /* one line */ *slot = 5;",
            "+    *slot = 6;",
            "+    /*",
            "+     * note",
            "+     */",
            "+    *slot = 7;",
            " }",
            "     /* opened in context",
            "+     * added note",
            "      */",
            "+    *slot = 8;",
            "+++ b/src/b.rs",
            "@@ -1,1 +1,2 @@",
            "+ * no block in this hunk",
            " fn g() {}",
        ])
        hits = comment_hits(diff)
        self.assertEqual([(h["file"], h["line"], h["text"]) for h in hits], [
            ("src/a.rs", 7, "// /* inside a line comment"),
            ("src/a.rs", 9, "/* one line */ *slot = 5;"),
            ("src/a.rs", 11, "/*"),
            ("src/a.rs", 12, "* note"),
            ("src/a.rs", 13, "*/"),
            ("src/a.rs", 17, "* added note"),
        ])

    def test_block_comment_state_after_a_line(self):
        cases = [
            ("*/", True, False),
            ("*//*", True, True),
            ("// x", False, False),
            ("/**/", False, False),
            ("/*/", False, True),
            ("\"\"/*", False, True),
            ("\"abc", False, False),
            ("\"a\"/*", False, True),
            ("\"\\\\\"/*", False, True),
            ("x/*", False, True),
            ("", True, True),
            ("", False, False),
        ]
        for text, inside, after in cases:
            self.assertIs(block_comment_after(text, inside), after, (text, inside))

    def test_lines_before_any_hunk_header_start_outside_a_block(self):
        self.assertEqual(comment_hits("\n".join(["+++ b/src/a.rs", "+*slot = 1;"])), [])

    def test_a_block_comment_ends_with_its_hunk(self):
        diff = "\n".join([
            "+++ b/src/a.rs",
            "@@ -1,1 +1,2 @@",
            "+/* open",
            " x",
            "@@ -9,1 +10,2 @@",
            "+*slot = 1;",
            " y",
        ])
        self.assertEqual([(h["line"], h["text"]) for h in comment_hits(diff)], [(1, "/* open")])

    def test_docstring_needs_a_def_class_or_module_start(self):
        diff = "\n".join([
            "+++ b/src/a.py",
            "@@ -1,9 +1,15 @@",
            " import os",
            "+'''Not first.'''",
            " def f(",
            "     a,",
            " ):",
            "+",
            "+    r\"\"\"Added under an existing header.\"\"\"",
            "     return a",
            " def g(): return 1",
            "+\"\"\"After a one-line def.\"\"\"",
            " class C:",
            "+    '''Class doc.'''",
            "     x = 1",
            "+    y = '''",
            "+'''",
            "+++ b/src/b.py",
            "@@ -0,0 +1,2 @@",
            "+",
            "+\"\"\"Module doc.\"\"\"",
        ])
        hits = comment_hits(diff)
        self.assertEqual([(h["file"], h["line"], h["markers"]) for h in hits],
                         [("src/a.py", 7, ["docstring"]), ("src/a.py", 12, ["docstring"]),
                          ("src/b.py", 2, ["docstring"])])

    def test_comments_gate_option(self):
        self.assertTrue(parse_spec(make_spec(["comments: allowed", "cargo test"])).comments_allowed)
        self.assertFalse(parse_spec(make_spec(["cargo test"])).comments_allowed)
        with self.assertRaisesRegex(LightjobError, "must read comments: allowed"):
            parse_spec(make_spec(["comments: forbidden", "cargo test"]))

    def test_repository_holds_no_comment_or_docstring(self):
        paths = [path for folder in ("lightjob", "tests", "bench") for path in sorted((ROOT / folder).glob("*.py"))]
        self.assertTrue(paths)
        for path in paths:
            source = path.read_text(encoding="utf-8")
            comments = [
                (tok.start[0], tok.string)
                for tok in tokenize.generate_tokens(io.StringIO(source).readline)
                if tok.type == tokenize.COMMENT and not (tok.start[0] == 1 and tok.string.startswith("#!"))
            ]
            self.assertEqual(comments, [], path)
            nodes = [node for node in ast.walk(ast.parse(source))
                     if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))]
            documented = [getattr(node, "name", "<module>") for node in nodes if ast.get_docstring(node) is not None]
            self.assertEqual(documented, [], path)

    def test_none_lines_are_no_deviation(self):
        notes = "## Deviations\n- None.\nNO DEVIATIONS\n* no-deviations!\nnone of X\nChanged X.\n"
        self.assertEqual(deviation_lines(notes), ["none of X", "Changed X."])

    def test_gate_options_and_env_block(self):
        spec = parse_spec(make_spec(["warm: true", "keep: target/", "keep: .cache/",
                                     "sibling: simdr=../simdr@abc123", "timeout: 5", "cargo test"]))
        self.assertTrue(spec.warm)
        self.assertEqual(spec.keep, ["target/", ".cache/"])
        self.assertEqual(spec.siblings, [{"name": "simdr", "path": "../simdr", "commit": "abc123"}])
        self.assertEqual(spec.timeout, 5)
        self.assertEqual(spec.commands, ["cargo test"])
        self.assertFalse(parse_spec(make_spec(["cargo test"])).warm)
        with self.assertRaisesRegex(LightjobError, "sibling: <name>=<path>@<commit>"):
            parse_spec(make_spec(["sibling: simdr", "cargo test"]))
        with self.assertRaisesRegex(LightjobError, "warm: true or warm: false"):
            parse_spec(make_spec(["warm: yes", "cargo test"]))
        env = parse_env(make_spec(["x"], [FENCE + "lightjob-env", "CARGO_TARGET_DIR=C:/builds/grit", "E=",
                                          FENCE]))
        self.assertEqual(env, {"CARGO_TARGET_DIR": "C:/builds/grit", "E": ""})
        self.assertEqual(parse_env(make_spec(["x"])), {})
        with self.assertRaisesRegex(LightjobError, "'1BAD=x'"):
            parse_env(make_spec(["x"], [FENCE + "lightjob-env", "1BAD=x", FENCE]))

    def test_indented_lines_belong_to_the_deviation_above(self):
        limits = ["  - " + text for text in ("a 64 KiB cap", "no retry", "one thread", "UTF-8 only", "no colour",
                                             "no Windows paths", "no sockets")]
        notes = "\n".join(["# Notes", "## Deviations", "- E2: limits:", *limits, "- R1: shorter output", "",
                           "## Gate", "  - not a deviation"])
        found = deviation_lines(notes)
        self.assertEqual(found, ["- E2: limits: " + " ".join(item.strip() for item in limits), "- R1: shorter output"])
        self.assertEqual([deviation_refs(line) for line in found], [["E2"], ["R1"]])
        nested = deviation_lines("## Deviations\n- kept the old cap\n    * because of R3\n\tand E1\n- other\n")
        self.assertEqual(nested, ["- kept the old cap * because of R3 and E1", "- other"])
        self.assertEqual(deviation_refs(nested[0]), ["R3", "E1"])
        self.assertEqual(deviation_lines("## Deviations\n  - first, indented\n  - second\n    - its detail\n"),
                         ["- first, indented", "- second - its detail"])
        self.assertEqual(deviation_lines("## Deviations\n- None.\n## Deviations\n  - R2: own item\n"),
                         ["- R2: own item"])
        self.assertEqual(deviation_lines("## Deviations\n- R1: one\n## Deviations\n  - R2: two\n"),
                         ["- R1: one", "- R2: two"])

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
                self.assertEqual(names, ["job_answer", "job_brief", "job_close", "job_deliver", "job_gate", "job_inspect",
                                         "job_judge", "job_lint", "job_merge", "job_note", "job_pay", "job_post", "job_prune",
                                         "job_question", "job_reopen", "job_resume",
                                         "job_status",
                                         "job_verdict"])
                called = ask({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                              "params": {"name": "job_status", "arguments": {}}})
                self.assertFalse(called["result"]["isError"])
                self.assertEqual(json.loads(called["result"]["content"][0]["text"]), {"jobs": []})
                missing = ask({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                               "params": {"name": "job_pay", "arguments": {"job": "7"}}})
                self.assertTrue(missing["result"]["isError"])
                self.assertIn("job_status", missing["result"]["content"][0]["text"])
                brief = ask({"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                             "params": {"name": "job_brief", "arguments": {"job": "7"}}})
                self.assertTrue(brief["result"]["isError"])
                self.assertIn("job 7 does not exist", brief["result"]["content"][0]["text"])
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
