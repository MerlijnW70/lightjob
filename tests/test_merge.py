import hashlib
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from lightjob import lint, merging
from lightjob.jobs import Lightjob
from lightjob.judge import GIT_ATTEMPTS, JUDGE_IDENTITY, parse_merge, undo_failed
from lightjob.server import tool_result
from lightjob.store import LightjobError, read_json, sha256_file
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import (FENCE, GATE_ANSWER, JobCase, build_delivery, build_template, cached, git, head_of,
                           load_tests, make_spec)

EMPTY_BLOCK = "the ```lightjob-merge block holds no command"
STEP = ("python -c \"import subprocess as s, pathlib as p; "
        "r = str(p.Path(open('.git/objects/info/alternates').read().strip()).parents[1]); "
        "exec(p.Path(r, '.git', 'step.py').read_text())\"")
ANSWER_STEP = "import sys; sys.path.insert(0, 'src'); import app; sys.exit(0 if app.answer() == 42 else 1)"
MOVE = "s.check_call(['git', '-C', r, 'commit', '--allow-empty', '-qm', 'moved'])"
TOUCH = "p.Path(r, 'src', 'app.py').write_text('local\\n')"
STAGE = "p.Path(r, 'README.md').write_text('staged\\n'); s.check_call(['git', '-C', r, 'add', 'README.md'])"
EXIT_3 = "import sys; sys.exit(3)"
SLEEP = "import time; time.sleep(60)"
ENV_READ_ONLY = ("import os, stat; open('ro.txt', 'w').close(); os.chmod('ro.txt', stat.S_IREAD); "
                 "assert os.environ['MERGE_FLAG'] == 'on'")
SIBLING_CHECK = "python -c \"import os, sys; sys.exit(0 if os.path.isfile('../lib/marker.txt') else 5)\""
NEW = "x = 1"
GOOD = "def answer():\n    return 42\n"
HOLD = """import sys, time
from pathlib import Path
git = Path(".git")
with open(sys.argv[1], "rb"):
    (git / "holding").write_text("", encoding="utf-8")
    end = time.time() + 60
    while not (git / "release").exists() and time.time() < end:
        time.sleep(0.02)
(git / "holding").unlink()
"""
HOLD_HOOK = f"""echo call >> .git/calls
if [ -f .git/holding ]; then
  if [ -f .git/release-on-retry ]; then
    touch .git/release
    while [ -f .git/holding ]; do sleep 0.02; done
  fi
  exit 0
fi
touch .git/held
{shlex.quote(sys.executable)} .git/hold.py "$(cat .git/hold-target)" > /dev/null 2>&1 < /dev/null &
while [ ! -f .git/holding ]; do sleep 0.02; done
"""
POSIX_HOLD_HOOK = """echo call >> .git/calls
if [ -f .git/holding ]; then
  if [ -f .git/release-on-retry ]; then
    rm -f .git/holding
    exit 0
  fi
  echo "error: Permission denied" >&2
  exit 1
fi
touch .git/holding
echo "error: Permission denied" >&2
exit 1
"""
LINES = "".join(f"line {n}\n" for n in range(1, 11))


def status_bytes(repo):
    return subprocess.run(["git", "status", "--porcelain"], cwd=repo, stdin=subprocess.DEVNULL,
                          capture_output=True).stdout


def git_path(repo, name):
    return Path(repo) / ".git" / name


def write_hook(repo, name, body):
    hook = git_path(repo, "hooks") / name
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\n" + body, encoding="utf-8", newline="\n")
    hook.chmod(0o755)


def hold_on_first_apply(repo, target, release_on_retry):
    if release_on_retry:
        (Path(repo) / ".git" / "release-on-retry").write_text("", encoding="utf-8")
    if os.name != "nt":
        write_hook(repo, "pre-applypatch", POSIX_HOLD_HOOK)
        return
    (Path(repo) / ".git" / "hold.py").write_text(HOLD, encoding="utf-8")
    (Path(repo) / ".git" / "hold-target").write_text(target, encoding="utf-8")
    write_hook(repo, "applypatch-msg", HOLD_HOOK)


def release(repo):
    if os.name != "nt":
        (Path(repo) / ".git" / "holding").unlink(missing_ok=True)
        return
    (Path(repo) / ".git" / "release").write_text("", encoding="utf-8")
    while (Path(repo) / ".git" / "holding").exists():
        time.sleep(0.02)


def calls(repo):
    return (Path(repo) / ".git" / "calls").read_text(encoding="utf-8").split()


def relocate(state, old, new):
    for path in Path(state).glob("jobs/*/job.json"):
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace(json.dumps(str(old))[1:-1], json.dumps(str(new))[1:-1]), encoding="utf-8")


def copy_case(source, target):
    for name in ("origin", "state"):
        shutil.copytree(source / name, target / name)
    relocate(target / "state", source.resolve(), target.resolve())


class MergeCase(JobCase):
    fresh = False
    gate_lines = [GATE_ANSWER, "mutants: off", "timeout: 4"]
    spec_extra = (FENCE + "lightjob-env", "MERGE_FLAG=on", FENCE, "")

    def spec_text(self, merge_lines=(STEP,)):
        extra = list(self.spec_extra)
        if merge_lines:
            extra += [FENCE + "lightjob-merge", *merge_lines, FENCE, ""]
        return make_spec(self.gate_lines, extra)

    def setUp(self):
        if self.fresh:
            super().setUp()
            self.prepare(self.base)
            return
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.base = Path(self.tmp.name)
        self.repo = self.base / "origin"
        self.rounds = 0
        folder, (self.commit, self.head, self.job, checks) = cached(("passed", self.spec_text()), self.build)
        self.assertTrue(all(c["passed"] for c in checks.values()), checks)
        copy_case(folder, self.base)
        self.app = Lightjob(self.base / "state")

    def build(self, folder):
        spec = self.spec_text()
        template, (commit, head, job) = cached(("template", spec, ()), lambda path: build_template(path, spec, ()))
        copy_case(template, folder)
        self.prepare(folder)
        app = Lightjob(folder / "state")
        maker = folder / "maker"
        maker.mkdir()
        files = tuple(self.good_files().items())
        app.deliver(job, build_delivery(maker, folder / "origin", commit, files, "# Notes", ()))
        report = app.judge(job)
        answers = [{"id": i["id"], "accept": True, "why": "fine"} for i in report["open_items"]]
        app.verdict(job, True, "", answers)
        merging.remove_tree(folder / "state" / "jobs" / job / "work")
        return commit, head, job, report["checks"]

    def prepare(self, base):
        with open(base / "origin" / ".git" / "config", "a", encoding="utf-8") as config:
            config.write("[user]\n\tname = Repo Owner\n\temail = owner@example.invalid\n")
        (base / "origin" / ".git" / "step.py").write_text(ANSWER_STEP, encoding="utf-8")

    def good_files(self):
        return {"src/app.py": GOOD, "src/New.py": NEW}

    def step(self, code):
        (self.repo / ".git" / "step.py").write_text(code, encoding="utf-8")

    def state(self):
        return git_path(self.repo, "HEAD").read_text(encoding="utf-8"), head_of(self.repo), status_bytes(self.repo)

    def assert_untouched(self, before, result=None):
        self.assertEqual(self.state(), before)
        self.assertFalse(git_path(self.repo, "rebase-apply").exists())
        if result is not None:
            self.assertFalse(result["merged"])
            self.assertEqual(result["head"], before[1])

    def assert_refused(self, message):
        before = self.state()
        with self.assertRaises(LightjobError) as raised:
            self.app.merge(self.job)
        self.assertIn(message, str(raised.exception))
        self.assert_untouched(before)
        self.assertNotIn("merges", self.job_json())
        return str(raised.exception)

    def job_json(self):
        return read_json(self.base / "state" / "jobs" / self.job / "job.json")

    def save_job(self, job):
        self.app.store.save_job(job)

    def file_at(self, rev, path):
        return git(["show", f"{rev}:{path}"], self.repo)


class MergePassTests(MergeCase):
    def test_a_failed_attempt_then_a_merge_of_a_paid_delivery_are_recorded(self):
        self.step(EXIT_3)
        failed = self.app.merge(self.job)
        self.assertFalse(failed["merged"])
        self.step(ENV_READ_ONLY + "; " + ANSWER_STEP)
        self.app.pay(self.job)
        old = head_of(self.repo)
        (self.repo / "README.md").write_text("local edit\n", encoding="utf-8")
        (self.repo / "notes.txt").write_text("mine\n", encoding="utf-8")
        result = self.app.merge(self.job)
        self.assertTrue(result["merged"], result)
        self.assertIsNone(result["failed"])
        self.assertEqual(result["job"], self.job)
        head = head_of(self.repo)
        self.assertEqual(result["head"], head)
        self.assertEqual(result["base"], old)
        self.assertEqual(git(["rev-parse", "HEAD^"], self.repo), old)
        self.assertEqual(git_path(self.repo, "HEAD").read_text(encoding="utf-8"), "ref: refs/heads/master\n")
        self.assertEqual(self.file_at("HEAD", "src/app.py"), GOOD.strip())
        self.assertEqual(git(["log", "-1", "--format=%cn <%ce>|%an"], self.repo),
                         "Repo Owner <owner@example.invalid>|Test Author")
        self.assertEqual(git(["diff", "--name-only", old, "HEAD"], self.repo).splitlines(),
                         ["src/New.py", "src/app.py"])
        self.assertFalse((self.repo / "notes.md").exists())
        self.assertFalse((self.repo / "gate.log").exists())
        self.assertEqual((self.repo / "README.md").read_text(encoding="utf-8"), "local edit\n")
        self.assertEqual(sorted(result["untested_local_changes"]), ["README.md", "notes.txt"])
        self.assertEqual([c["exit_code"] for c in result["commands"]], [0])
        command = result["commands"][0]
        self.assertEqual(command["command"], STEP)
        self.assertEqual(command["log_sha256"], sha256_file(command["log"]))
        self.assertGreaterEqual(command["seconds"], 0)
        attempt = Path(command["log"]).parents[1]
        self.assertEqual(attempt.parent, self.base / "state" / "jobs" / self.job / "merges")
        self.assertTrue(attempt.name.startswith("2-"), attempt)
        self.assertEqual(sorted(p.name for p in attempt.iterdir()), ["logs"])
        self.assertNotIn("cleanup", result)
        self.assertEqual(result["attempt"], 2)
        self.assertEqual(result["delivery"], 1)
        self.assertEqual(result["spec_version"], 1)
        recorded = self.app.status(self.job)
        self.assertEqual(recorded["merges"], [{k: v for k, v in r.items() if k not in ("job", "clear_safe")} for r in (failed, result)])
        self.assertEqual(recorded["job"]["merges"], recorded["merges"])
        with self.assertRaises(LightjobError) as raised:
            self.app.merge(self.job)
        self.assertEqual(str(raised.exception),
                         f"job {self.job} is already merged at HEAD {head}; a job is merged once")

    def test_the_brief_shows_the_merge_block(self):
        self.assertEqual(self.app.brief(self.job)["gate"]["merge"], [STEP])


class GateFallbackTests(MergeCase):
    def test_without_a_block_the_gate_commands_are_merged_with_siblings(self):
        lib = self.base / "lib"
        lib.mkdir()
        git(["init", "--quiet"], lib)
        (lib / "marker.txt").write_text("lib", encoding="utf-8")
        git(["add", "-A"], lib)
        git(["commit", "--quiet", "-m", "lib"], lib)
        job = self.job_json()
        attempt = self.base / "attempt"
        attempt.mkdir()
        text = make_spec([GATE_ANSWER, SIBLING_CHECK, "sibling: lib=../lib@HEAD"])
        result = merging.merge_delivery(job, job["deliveries"][0], text, attempt)
        self.assertTrue(result["merged"], result)
        self.assertEqual([c["command"] for c in result["commands"]], [GATE_ANSWER, SIBLING_CHECK])
        self.assertEqual(sorted(p.name for p in attempt.iterdir()), ["logs"])
        self.assertEqual(self.file_at("HEAD", "src/app.py"), GOOD.strip())

    def test_the_brief_shows_the_gate_commands_without_a_block(self):
        job = self.job_json()
        committed = self.spec_text(())
        (self.repo / "docs" / "spec.md").write_bytes(committed.encode("utf-8"))
        git(["commit", "--quiet", "-am", "no merge block"], self.repo)
        version = {**job["versions"][0], "commit": head_of(self.repo),
                   "commit_sha256": hashlib.sha256(committed.encode("utf-8")).hexdigest()}
        self.save_job({**job, "commit": version["commit"], "versions": [version],
                       "spec": {**job["spec"], "commit_sha256": version["commit_sha256"]}})
        self.assertEqual(self.app.brief(self.job)["gate"]["merge"], [GATE_ANSWER])

    def test_an_old_job_merges_on_top_of_a_moved_head_over_mcp(self):
        job = self.job_json()
        job.pop("versions")
        for delivery in job["deliveries"]:
            delivery.pop("version")
        self.save_job(job)
        self.assertEqual(self.app.status(self.job)["merges"], [])
        (self.repo / "README.md").write_text("moved on\n", encoding="utf-8")
        git(["commit", "--quiet", "-am", "moved"], self.repo)
        moved = head_of(self.repo)
        answer = tool_result(self.app, {"name": "job_merge", "arguments": {"job": int(self.job)}})
        self.assertFalse(answer["isError"], answer)
        result = json.loads(answer["content"][0]["text"])
        self.assertTrue(result["merged"], result)
        self.assertEqual(result["spec_version"], 1)
        self.assertEqual([c["exit_code"] for c in result["commands"]], [0])
        self.assertEqual(result["base"], moved)
        self.assertEqual(git(["rev-parse", "HEAD^"], self.repo), moved)
        self.assertEqual(self.file_at("HEAD", "README.md"), "moved on")
        self.assertEqual(self.file_at("HEAD", "src/app.py"), GOOD.strip())
        self.assertEqual(result["untested_local_changes"], [])
        again = tool_result(self.app, {"name": "job_merge", "arguments": {"job": self.job}})
        self.assertTrue(again["isError"])
        self.assertIn("already merged", again["content"][0]["text"])


class RefusalTests(MergeCase):
    def test_a_closed_job_is_refused(self):
        self.app.close(self.job, "dropped")
        self.assert_refused(f"job {self.job} is closed: dropped")

    def test_a_pass_of_another_sha256_is_refused(self):
        job = self.job_json()
        job["verdicts"][0]["delivery_sha256"] = "0" * 64
        self.save_job(job)
        self.assert_refused("has no passing verdict")

    def test_a_pass_of_an_older_delivery_is_refused(self):
        self.app.deliver(self.job, self.delivery({"src/app.py": "def answer():\n    return 41\n"}))
        self.assert_refused("its latest delivery 2 (")

    def test_a_tar_changed_after_the_verdict_is_refused(self):
        tar = Path(self.job_json()["deliveries"][0]["tar"])
        tar.write_bytes(tar.read_bytes() + b"\0")
        message = self.assert_refused(f"job {self.job} cannot be merged: delivery 1 was altered: its tar hashes to ")
        self.assertIn(sha256_file(tar), message)

    def test_a_spec_version_that_no_longer_matches_is_refused(self):
        job = self.job_json()
        job["versions"][0]["commit_sha256"] = "f" * 64
        self.save_job(job)
        message = self.assert_refused(f"job {self.job} cannot be merged: spec sha256 mismatch: docs/spec.md at ")
        self.assertIn("the job was posted with " + "f" * 64, message)

    def test_a_dirty_touched_path_is_refused(self):
        (self.repo / "src" / "app.py").write_text("local\n", encoding="utf-8")
        message = self.assert_refused("job_merge refused: local changes in ")
        self.assertIn("touch paths the patches change: src/app.py; commit or stash them first", message)
        self.assertEqual(list((self.base / "state" / "jobs" / self.job / "merges").glob("*/work")), [])

    def test_a_dirty_created_path_with_other_case_is_refused_when_case_is_ignored(self):
        git(["config", "core.ignorecase", "true"], self.repo)
        (self.repo / "src" / "new.py").write_text("mine\n", encoding="utf-8")
        self.assert_refused("touch paths the patches change: src/new.py;")

    def test_a_status_that_fails_is_refused(self):
        git_path(self.repo, "index").write_bytes(b"not an index")
        with self.assertRaises(LightjobError) as raised:
            self.app.merge(self.job)
        self.assertIn(f"git status --porcelain -z --untracked-files=all failed in {self.repo.resolve()}: ",
                      str(raised.exception))
        self.assertNotIn("merges", self.job_json())

    def test_a_staged_change_is_refused(self):
        (self.repo / "README.md").write_text("staged\n", encoding="utf-8")
        git(["add", "README.md"], self.repo)
        self.assert_refused("differs from HEAD; commit or unstage those changes first")

    def test_an_operation_in_progress_is_refused(self):
        for name in ("rebase-merge", "MERGE_HEAD", "CHERRY_PICK_HEAD"):
            path = git_path(self.repo, name)
            if name == "rebase-merge":
                path.mkdir()
            else:
                path.write_text(head_of(self.repo) + "\n", encoding="utf-8")
            self.assert_refused(f"a git operation is in progress in {self.repo.resolve()}: {name} exists")
            if name == "rebase-merge":
                path.rmdir()
            else:
                path.unlink()

    def test_a_git_am_in_progress_is_refused_and_left_alone(self):
        write_hook(self.repo, "applypatch-msg", "exit 1\n")
        patch = next((self.base / "state" / "jobs" / self.job / "deliveries" / "1" / "files" / "patches").glob("*"))
        stuck = subprocess.run(["git", "am", str(patch)], cwd=self.repo, stdin=subprocess.DEVNULL,
                               capture_output=True)
        self.assertNotEqual(stuck.returncode, 0)
        (git_path(self.repo, "hooks") / "applypatch-msg").unlink()
        before = self.state()
        with self.assertRaises(LightjobError) as raised:
            self.app.merge(self.job)
        self.assertIn("rebase-apply exists; finish or abort it first", str(raised.exception))
        self.assertEqual(self.state(), before)
        self.assertTrue(git_path(self.repo, "rebase-apply").is_dir())


class FreshRefusalTests(MergeCase):
    fresh = True

    def test_a_job_without_delivery_is_refused(self):
        self.assert_refused("has no delivery yet")

    def test_a_failed_delivery_is_refused(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        self.app.verdict(self.job, False, "no", [])
        message = self.assert_refused(f"job {self.job} cannot be merged: its latest delivery 1 (")
        self.assertIn("has no passing verdict", message)


class FailureTests(MergeCase):
    def test_a_failing_merge_command_leaves_the_repository(self):
        self.step(EXIT_3)
        before = self.state()
        result = self.app.merge(self.job)
        self.assert_untouched(before, result)
        self.assertEqual(result["failed"], f"merge command 1 exited 3: {STEP}")
        self.assertEqual([c["exit_code"] for c in result["commands"]], [3])

    def test_a_conflicting_patch_leaves_the_repository(self):
        (self.repo / "src" / "app.py").write_text("def answer():\n    return 7\n", encoding="utf-8")
        git(["commit", "--quiet", "-am", "conflict"], self.repo)
        before = self.state()
        result = self.app.merge(self.job)
        self.assert_untouched(before, result)
        self.assertTrue(result["failed"].startswith(f"the patches do not apply on HEAD {before[1]}: "), result)
        self.assertEqual(result["commands"], [])

    def test_head_moved_while_testing_leaves_the_repository(self):
        self.step(MOVE)
        branch, old, status = self.state()
        result = self.app.merge(self.job)
        moved = head_of(self.repo)
        self.assertNotEqual(moved, old)
        self.assertEqual(git(["rev-parse", "HEAD^"], self.repo), old)
        self.assertEqual(self.state(), (branch, moved, status))
        self.assertFalse(result["merged"])
        self.assertEqual(result["head"], moved)
        self.assertEqual(result["failed"], f"HEAD of {self.repo.resolve()} moved from {old} to {moved} "
                                           "while the merge commands ran")
        self.assertEqual(self.file_at("HEAD", "src/app.py"), "def answer():\n    return 0")

    def test_a_touched_path_dirtied_while_testing_is_not_applied(self):
        self.step(TOUCH)
        old = head_of(self.repo)
        result = self.app.merge(self.job)
        self.assertFalse(result["merged"])
        self.assertEqual(head_of(self.repo), old)
        self.assertIn("touch paths the patches change: src/app.py;", result["failed"])
        self.assertEqual((self.repo / "src" / "app.py").read_text(encoding="utf-8"), "local\n")

    def test_a_change_staged_while_testing_is_not_applied(self):
        self.step(STAGE)
        old = head_of(self.repo)
        result = self.app.merge(self.job)
        self.assertFalse(result["merged"])
        self.assertEqual(head_of(self.repo), old)
        self.assertTrue(result["failed"].endswith("differs from HEAD; commit or unstage those changes first"))


class TimeoutTests(MergeCase):
    start_first = True

    def test_a_merge_command_that_times_out_leaves_the_repository(self):
        self.step(SLEEP)
        before = self.state()
        result = self.app.merge(self.job)
        self.assert_untouched(before, result)
        self.assertEqual(result["failed"], f"merge command 1 timed out after 4.0 s: {STEP}")
        self.assertEqual(len(result["commands"]), 1)
        self.assertTrue(result["commands"][0]["timed_out"])


class RepositoryApplyTests(MergeCase):
    def test_a_failing_apply_in_the_repository_restores_it(self):
        write_hook(self.repo, "applypatch-msg", "exit 1\n")
        (self.repo / "README.md").write_text("local edit\n", encoding="utf-8")
        before = self.state()
        result = self.app.merge(self.job)
        self.assert_untouched(before, result)
        self.assertTrue(result["failed"].startswith(f"git am in {self.repo.resolve()} failed: "), result)
        self.assertTrue(result["failed"].endswith("; the repository was restored"))
        self.assertEqual(result["untested_local_changes"], ["README.md"])

    def test_a_file_held_during_the_first_apply_is_retried_and_merged(self):
        hold_on_first_apply(self.repo, "src/app.py", True)
        old = head_of(self.repo)
        result = self.app.merge(self.job)
        release(self.repo)
        self.assertTrue(result["merged"], result)
        self.assertEqual(calls(self.repo), ["call", "call"])
        self.assertEqual(git(["rev-parse", "HEAD^"], self.repo), old)
        self.assertEqual(self.file_at("HEAD", "src/app.py"), GOOD.strip())
        self.assertEqual((self.repo / "src" / "New.py").read_text(encoding="utf-8").strip(), NEW)
        self.assertEqual(status_bytes(self.repo), b"")
        self.assertFalse((self.repo / ".git" / "holding").exists())

    def test_a_file_held_through_every_attempt_fails_and_restores_the_repository(self):
        hold_on_first_apply(self.repo, "src/app.py", False)
        (self.repo / "README.md").write_text("local edit\n", encoding="utf-8")
        before = self.state()
        result = self.app.merge(self.job)
        held = (self.repo / ".git" / "holding").exists()
        release(self.repo)
        self.assertTrue(held)
        self.assertEqual(calls(self.repo), ["call"] * GIT_ATTEMPTS)
        self.assert_untouched(before, result)
        self.assertIn("Permission denied", result["failed"])
        self.assertTrue(result["failed"].startswith(f"git am in {self.repo.resolve()} failed: "), result)
        self.assertTrue(result["failed"].endswith("; the repository was restored"))
        self.assertFalse((self.repo / "src" / "New.py").exists())
        self.assertEqual((self.repo / "README.md").read_text(encoding="utf-8"), "local edit\n")

    def test_a_tree_that_differs_is_undone(self):
        write_hook(self.repo, "post-applypatch", "echo extra > extra.txt\ngit add extra.txt\ngit commit -qm extra\n")
        before = self.state()
        result = self.app.merge(self.job)
        self.assert_untouched(before, result)
        self.assertIn("differs from the tested tree", result["failed"])
        self.assertTrue(result["failed"].endswith("; the apply was undone"))
        self.assertFalse((self.repo / "extra.txt").exists())

    def test_a_missing_identity_leaves_the_repository(self):
        git(["config", "user.name", ""], self.repo)
        git(["config", "user.email", ""], self.repo)
        before = self.state()
        result = self.app.merge(self.job)
        self.assert_untouched(before, result)
        self.assertTrue(result["failed"].startswith(f"no git identity in {self.repo.resolve()}: "), result)
        self.assertTrue(result["failed"].endswith("; set user.name and user.email"))


class MergeBlockTests(unittest.TestCase):
    def test_no_block_gives_none(self):
        self.assertIsNone(parse_merge(make_spec([GATE_ANSWER])))

    def test_a_block_gives_its_commands(self):
        text = make_spec([GATE_ANSWER], [FENCE + "lightjob-merge", "  one  ", "", "two", FENCE, ""])
        self.assertEqual(parse_merge(text), ["one", "two"])

    def test_an_empty_block_is_refused_naming_the_block(self):
        text = make_spec([GATE_ANSWER], [FENCE + "lightjob-merge", "", FENCE, ""])
        with self.assertRaises(LightjobError) as raised:
            parse_merge(text)
        self.assertTrue(str(raised.exception).startswith(EMPTY_BLOCK))

    def test_job_post_refuses_an_empty_block(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            repo = Path(folder) / "repo"
            repo.mkdir()
            git(["init", "--quiet"], repo)
            (repo / "spec.md").write_text(make_spec([GATE_ANSWER], [FENCE + "lightjob-merge", FENCE, ""]),
                                          encoding="utf-8")
            git(["add", "-A"], repo)
            git(["commit", "--quiet", "-m", "spec"], repo)
            commit = git(["rev-parse", "HEAD"], repo)
            text = (repo / "spec.md").read_text(encoding="utf-8")
            self.assertEqual([f[:len(EMPTY_BLOCK)] for f in lint.spec_faults(repo, commit, text)], [EMPTY_BLOCK])
            with self.assertRaisesRegex(LightjobError, "^the ```lightjob-merge block holds no command"):
                Lightjob(Path(folder) / "state").post("spec.md", str(repo), commit, 1, "empty merge")


class HelperTests(unittest.TestCase):
    def patched_repo(self, folder):
        repo = Path(folder) / "repo"
        repo.mkdir()
        git(["init", "--quiet"], repo)
        git(["config", "user.name", "Repo Owner"], repo)
        git(["config", "user.email", "owner@example.invalid"], repo)
        (repo / "t.txt").write_text(LINES, encoding="utf-8")
        (repo / "u.txt").write_text("user\n", encoding="utf-8")
        git(["add", "-A"], repo)
        git(["commit", "--quiet", "-m", "one"], repo)
        head = git(["rev-parse", "HEAD"], repo)
        (repo / "t.txt").write_text(LINES.replace("line 2\n", "line two\n"), encoding="utf-8")
        (repo / "new").mkdir()
        (repo / "new" / "b.txt").write_text("born\n", encoding="utf-8")
        git(["add", "-A"], repo)
        git(["commit", "--quiet", "-m", "two"], repo)
        git(["format-patch", "--quiet", "-1", "-o", str(Path(folder) / "patches")], repo)
        git(["reset", "--quiet", "--hard", head], repo)
        return repo, head, next((Path(folder) / "patches").iterdir())

    def test_restore_aborts_the_am_and_resets_only_the_touched_paths(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            repo, head, patch = self.patched_repo(folder)
            write_hook(repo, "applypatch-msg", "exit 1\n")
            failed = subprocess.run(["git", "am", "--quiet", str(patch)], cwd=repo, stdin=subprocess.DEVNULL,
                                    capture_output=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertTrue(git_path(repo, "rebase-apply").is_dir())
            (repo / "t.txt").write_text("half applied\n", encoding="utf-8")
            (repo / "new").mkdir()
            (repo / "new" / "b.txt").write_text("half born\n", encoding="utf-8")
            (repo / "u.txt").write_text("user edit\n", encoding="utf-8")
            merging.restore(repo, head, ["t.txt", "new/b.txt"])
            self.assertFalse(git_path(repo, "rebase-apply").exists())
            self.assertEqual((repo / "t.txt").read_text(encoding="utf-8"), LINES)
            self.assertFalse((repo / "new" / "b.txt").exists())
            self.assertEqual((repo / "u.txt").read_text(encoding="utf-8"), "user edit\n")
            self.assertEqual(git(["rev-parse", "HEAD"], repo), head)
            self.assertEqual(status_bytes(repo), b" M u.txt\n")

    def test_restore_of_created_paths_only_stays_on_the_branch(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            repo, head, patch = self.patched_repo(folder)
            (repo / "new").mkdir()
            (repo / "new" / "b.txt").write_text("half born\n", encoding="utf-8")
            merging.restore(repo, head, ["new/b.txt"])
            self.assertFalse((repo / "new" / "b.txt").exists())
            self.assertEqual(git_path(repo, "HEAD").read_text(encoding="utf-8"), "ref: refs/heads/master\n")
            self.assertEqual(status_bytes(repo), b"")

    def test_a_clone_apply_that_creates_a_file_then_is_denied_is_undone_and_retried(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            repo, head, patch = self.patched_repo(folder)
            hold_on_first_apply(repo, "t.txt", True)
            seen = []

            def undo(args):
                seen.append((repo / "new" / "b.txt").exists())
                undo_failed(args, repo)

            am = merging.apply_patches(repo, JUDGE_IDENTITY, [patch], undo)
            release(repo)
            self.assertEqual(am.returncode, 0, merging.output(am))
            self.assertEqual(seen, [True])
            self.assertEqual(calls(repo), ["call", "call"])
            self.assertEqual((repo / "t.txt").read_text(encoding="utf-8"), LINES.replace("line 2\n", "line two\n"))
            self.assertEqual((repo / "new" / "b.txt").read_text(encoding="utf-8"), "born\n")
            self.assertEqual(git(["rev-parse", "HEAD^"], repo), head)

    def test_apply_patches_falls_back_to_a_three_way_merge_without_an_undo(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            repo, head, patch = self.patched_repo(folder)
            (repo / "t.txt").write_text(LINES.replace("line 5\n", "line five\n"), encoding="utf-8")
            git(["commit", "--quiet", "-am", "five"], repo)
            plain = subprocess.run(["git", "apply", "--check", str(patch)], cwd=repo, stdin=subprocess.DEVNULL,
                                   capture_output=True)
            self.assertNotEqual(plain.returncode, 0)
            undos = []
            am = merging.apply_patches(repo, JUDGE_IDENTITY, [patch], undos.append)
            self.assertEqual(am.returncode, 0, merging.output(am))
            self.assertEqual(undos, [])
            self.assertEqual((repo / "t.txt").read_text(encoding="utf-8"),
                             LINES.replace("line 2\n", "line two\n").replace("line 5\n", "line five\n"))
            self.assertEqual((repo / "new" / "b.txt").read_text(encoding="utf-8"), "born\n")
            self.assertEqual(git(["log", "-1", "--format=%s|%cn"], repo), "two|lightjob judge")

    def test_split_dirty_folds_case_only_when_asked(self):
        dirty = ["src/new.py", "README.md", "Src/App.py"]
        touched = ["src/New.py", "src/App.py"]
        self.assertEqual(merging.split_dirty(dirty, touched, lambda: True),
                         (["src/new.py", "Src/App.py"], ["README.md"]))
        self.assertEqual(merging.split_dirty(dirty, touched, lambda: False),
                         ([], ["src/new.py", "README.md", "Src/App.py"]))
        self.assertEqual(merging.split_dirty(["src/App.py"], touched, lambda: False), (["src/App.py"], []))
        self.assertEqual(merging.split_dirty([], touched, lambda: 1 / 0), ([], []))

    def test_remove_tree_removes_read_only_files(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            tree = Path(folder) / "tree"
            (tree / "sub").mkdir(parents=True)
            locked = tree / "sub" / "locked.txt"
            locked.write_text("x", encoding="utf-8")
            os.chmod(locked, stat.S_IREAD)
            self.assertIsNone(merging.remove_tree(tree))
            self.assertFalse(tree.exists())

    def test_remove_tree_reports_a_failure(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            path = Path(folder) / "file.txt"
            path.write_text("x", encoding="utf-8")
            message = merging.remove_tree(path)
            self.assertTrue(message.startswith(f"cannot remove {path}: "), message)
            self.assertTrue(path.exists())


if __name__ == "__main__":
    unittest.main()
