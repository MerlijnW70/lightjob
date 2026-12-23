import os
import shutil
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

from lightjob import judge
from lightjob.jobs import Lightjob
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_prune_cli
from test_lightjob import JobCase, git

UNTRACKED = "untracked files"
ELSEWHERE = "commits on another branch, tag or stash"
HOLDS = "holds a job's repository or the state directory"
UNREADABLE = "git could not read it"
STATUS = ["status", "--porcelain", "--untracked-files=all", "--", ".", ":(exclude,glob)**/__pycache__/*.pyc"]
COUNT = ["rev-list", "--count", "--all", "--not", "HEAD", "--remotes"]


class PruneKeepsWorkTests(JobCase):
    make_worker_clone = test_prune_cli.PruneTests.make_worker_clone
    finish_job_with_clone = test_prune_cli.PruneTests.finish_job_with_clone
    post_extra = test_prune_cli.PruneTests.post_extra

    def setUp(self):
        super().setUp()
        self.worker = (self.base / "w-work").resolve()

    def paid_clone(self):
        git(["clone", "--quiet", str(self.repo), str(self.worker)], self.base)
        self.app._record_clone(self.job, self.worker, self.commit)
        self.app.store.save_job({**self.app.store.load_job(self.job), "payment": {"amount": 10}})

    def write(self, name, text="keep me\n"):
        path = self.worker / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def stash(self):
        self.write("src/app.py", "def answer():\n    return 7\n")
        git(["stash", "--quiet"], self.worker)

    def clones(self, result):
        return [item["path"] for item in result["pruned"] if item["kind"] == "clone"]

    def assert_kept(self, why, dry_run=False, app=None):
        result = (app or self.app).prune(dry_run=dry_run, clones=True)
        self.assertEqual(result.get("kept"), [{"job": self.job, "path": str(self.worker), "why": why}])
        self.assertEqual(self.clones(result), [])
        self.assertTrue((self.worker / ".git").is_dir())

    def assert_not_kept(self, dry_run=False):
        result = self.app.prune(dry_run=dry_run, clones=True)
        self.assertEqual(self.clones(result), [str(self.worker)])
        self.assertNotIn("kept", result)
        self.assertEqual(self.worker.exists(), dry_run)

    def test_r1_e1_an_untracked_file_keeps_the_clone_until_git_ignores_it(self):
        self.paid_clone()
        note = self.write("drafts/note.txt")
        self.assert_kept(UNTRACKED, dry_run=True)
        self.assert_kept(UNTRACKED)
        self.assertEqual(note.read_text(encoding="utf-8"), "keep me\n")
        self.write(".git/info/exclude", "drafts/\n")
        self.assert_not_kept()

    def test_e2_only_bytecode_in_a_pycache_folder_is_ignored(self):
        self.make_worker_clone(self.worker.name)
        self.finish_job_with_clone(self.job, self.worker)
        self.write("src/__pycache__/app.cpython-313.pyc")
        for name in ("src/__pycache__/keep.txt", "src/loose.pyc"):
            with self.subTest(name=name):
                path = self.write(name)
                self.assert_kept(UNTRACKED)
                self.assertTrue(path.is_file())
                path.unlink()
        self.assert_not_kept()

    def test_r2_e3_a_commit_only_on_a_stash_branch_or_tag_keeps_the_clone(self):
        self.paid_clone()
        self.stash()
        self.assert_kept(ELSEWHERE)
        git(["stash", "drop", "--quiet"], self.worker)
        side = git(["commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "side work"], self.worker)
        for kind in ("branch", "tag"):
            with self.subTest(kind=kind):
                git([kind, "side", side], self.worker)
                self.assert_kept(ELSEWHERE)
                git([kind, "-D" if kind == "branch" else "-d", "side"], self.worker)
        self.assert_not_kept()

    def test_r3_e4_a_clone_that_holds_a_job_repository_is_kept(self):
        self.paid_clone()
        store = self.app.store
        second = store.load_job(self.app.post("docs/spec.md", str(self.worker), self.commit, 10, "second")["id"])
        self.assertTrue(os.path.samefile(second["repo"], self.worker))
        deep = self.worker / "deep" / "repo"
        for state, fields, repo in (("open", {}, self.worker), ("paid", {"payment": {"amount": 10}}, self.worker),
                                    ("closed", {"closed": {"reason": "done"}}, deep)):
            with self.subTest(state=state):
                job = {**second, **fields, "repo": os.path.normcase(str(repo))}
                store.save_job(job)
                self.assertEqual(self.app.state(job), state)
                self.assert_kept(HOLDS)
        for repo in (self.worker.parent, self.worker.with_name("w-work-2")):
            with self.subTest(repo=repo.name):
                store.save_job({**second, "repo": str(repo)})
                self.assert_not_kept(dry_run=True)

    def test_r3_a_clone_that_holds_the_state_directory_is_kept(self):
        self.paid_clone()
        inner = self.worker / "deep" / "state"
        shutil.copytree(self.app.store.root, inner)
        self.assert_kept(HOLDS, app=Lightjob(inner))
        self.assert_kept(UNTRACKED)

    def failing_probe(self, broken):
        real = judge.git_probe

        def probe(args, cwd):
            if Path(cwd) == self.worker and broken in args:
                return None
            return real(args, cwd)

        return mock.patch.object(judge, "git_probe", probe)

    def test_r4_r5_an_unreadable_clone_is_kept_and_the_first_reason_wins(self):
        self.paid_clone()
        for flag in ("--untracked-files=all", "--all"):
            with self.subTest(flag=flag), self.failing_probe(flag):
                self.assert_kept(UNREADABLE)
        self.stash()
        with self.failing_probe("--untracked-files=all"):
            self.assert_kept(UNREADABLE)
        self.write("note.txt")
        self.assert_kept(UNTRACKED)
        with self.failing_probe("--all"):
            self.assert_kept(UNREADABLE)
            self.app.post("docs/spec.md", str(self.worker), self.commit, 10, "second")
            self.assert_kept(HOLDS)

    def test_r5_kept_names_each_clone_once_and_only_if_it_was_removable_before(self):
        self.paid_clone()
        self.write("note.txt")
        self.assertNotIn("kept", self.app.prune(dry_run=True))
        second = self.post_extra("same clone")
        self.app.store.save_job({**self.app.store.load_job(self.job), "id": second})
        self.app._record_clone(second, self.worker, self.commit)
        self.assert_kept(UNTRACKED)
        self.write("src/app.py", "def answer():\n    return 9\n")
        self.assertNotIn("kept", self.app.prune(clones=True))
        git(["commit", "--quiet", "-am", "not delivered"], self.worker)
        self.assertNotIn("kept", self.app.prune(clones=True))
        self.worker.rename(self.worker.with_name("moved"))
        self.assertNotIn("kept", self.app.prune(clones=True))

    def commands_of(self, **options):
        real, thread, commands = subprocess.run, threading.get_ident(), []

        def run(command, *args, **kwargs):
            if threading.get_ident() == thread:
                commands.append((command, Path(kwargs["cwd"])))
            return real(command, *args, **kwargs)

        with mock.patch.object(subprocess, "run", run):
            self.app.prune(dry_run=True, **options)
        return commands

    def test_r6_resume_clone_is_unchanged_and_only_clones_starts_git(self):
        self.paid_clone()
        self.write("note.txt")
        job = self.app.store.load_job(self.job)
        self.assertEqual(self.app.resume_clone(job, "paid"), {
            "path": str(self.worker), "exists": True, "dirty": False, "undelivered": 0,
            "temporary": self.app.in_temp_root(str(self.worker)), "warnings": []})
        self.assertEqual(self.commands_of(), [])
        self.assertEqual(self.commands_of(clones=True), [
            (["git", "--no-optional-locks", *args], self.worker) for args in (
                ["status", "--porcelain", "--untracked-files=no"],
                ["rev-list", "--count", f"{self.commit}..HEAD"], STATUS, COUNT)])


if __name__ == "__main__":
    unittest.main()
