import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from lightjob import store
from lightjob.judge import GIT_ATTEMPTS, GIT_PAUSE, created_paths, denied, retried, undo_failed
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import GIT_ENV, git, load_tests, private_copy

REAL_REPLACE = os.replace


class WriteAtomicRetryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.target = self.folder / "job.json"

    def tearDown(self):
        self.tmp.cleanup()

    def leftovers(self):
        return sorted(p.name for p in self.folder.iterdir() if p.name != "job.json")

    def test_a_replace_that_fails_twice_then_succeeds_writes_the_file(self):
        calls, pauses = [], []
        own = private_copy(store)
        own.time = SimpleNamespace(monotonic=lambda: sum(pauses), sleep=pauses.append)

        def flaky(source, target):
            calls.append(target)
            if len(calls) <= 2:
                raise PermissionError(13, "The process cannot access the file", str(target))
            REAL_REPLACE(source, target)

        self.target.write_bytes(b"old\n")
        own.write_atomic(self.target, b"new\n", replace=flaky)
        self.assertEqual(self.target.read_bytes(), b"new\n")
        self.assertEqual(calls, [self.target] * 3)
        self.assertEqual(pauses, [0.01, 0.02])
        self.assertEqual(self.leftovers(), [])

    def test_a_replace_that_keeps_failing_raises_the_last_error_after_the_limit(self):
        errors = []

        def locked(source, target):
            errors.append(PermissionError(13, f"locked {len(errors)}", str(target)))
            raise errors[-1]

        self.target.write_bytes(b"old\n")
        start = time.monotonic()
        with self.assertRaises(PermissionError) as caught:
            store.write_atomic(self.target, b"new\n", replace=locked, seconds=0.5)
        elapsed = time.monotonic() - start
        self.assertIs(caught.exception, errors[-1])
        self.assertGreaterEqual(elapsed, 0.5)
        self.assertLess(elapsed, 1.5)
        self.assertGreater(len(errors), 4)
        self.assertLess(len(errors), 12)
        self.assertEqual(self.target.read_bytes(), b"old\n")
        self.assertEqual(self.leftovers(), [])

    def test_other_errors_raise_at_once(self):
        calls = []

        def broken(source, target):
            calls.append(target)
            raise OSError(22, "Invalid argument", str(target))

        start = time.monotonic()
        with self.assertRaises(OSError) as caught:
            store.write_atomic(self.target, b"new\n", replace=broken)
        self.assertNotIsInstance(caught.exception, PermissionError)
        self.assertEqual(len(calls), 1)
        self.assertLess(time.monotonic() - start, 0.5)
        self.assertFalse(self.target.exists())
        self.assertEqual(self.leftovers(), [])

    def test_the_default_is_os_replace_with_two_seconds(self):
        self.assertEqual(store.REPLACE_SECONDS, 2.0)
        store.write_atomic(self.target, b"plain\n")
        self.assertEqual(self.target.read_bytes(), b"plain\n")
        self.assertEqual(self.leftovers(), [])


class Proc:
    def __init__(self, returncode, stderr=""):
        self.returncode = returncode
        self.stderr = stderr


class GitRetryTests(unittest.TestCase):
    def run_through(self, outcomes):
        runs, undos = [], []
        self.pauses = []

        def run():
            runs.append(len(runs))
            return outcomes[len(runs) - 1]

        proc = retried(run, lambda: undos.append(len(runs)), pause=self.pauses.append)
        return proc, len(runs), undos

    def test_an_access_error_is_retried_until_the_command_succeeds(self):
        done = Proc(0)
        proc, runs, undos = self.run_through([Proc(1, "unable to write file x: Permission denied"),
                                              Proc(128, "fatal: Permission denied"), done])
        self.assertIs(proc, done)
        self.assertEqual((runs, undos), (3, [1, 2]))
        self.assertEqual(self.pauses, [GIT_PAUSE, 2 * GIT_PAUSE])
        self.assertEqual(GIT_PAUSE, 0.2)

    def test_three_access_errors_give_the_last_one(self):
        last = Proc(1, "error: Permission denied (third)")
        proc, runs, undos = self.run_through([Proc(1, "Permission denied"), Proc(1, "Permission denied"), last,
                                              Proc(0)])
        self.assertIs(proc, last)
        self.assertEqual((runs, undos), (3, [1, 2]))
        self.assertEqual(GIT_ATTEMPTS, 3)

    def test_other_errors_and_success_run_once(self):
        for first in (Proc(1, "fatal: not a git repository"), Proc(0, "Permission denied")):
            proc, runs, undos = self.run_through([first, Proc(0)])
            self.assertIs(proc, first)
            self.assertEqual((runs, undos), (1, []))
            self.assertEqual(self.pauses, [])

    def test_a_lost_index_write_is_an_access_error_and_is_retried(self):
        done = Proc(0)
        proc, runs, undos = self.run_through([Proc(128, "fatal: unable to write new index file"),
                                              Proc(128, "fatal: Unable to write index file"), done])
        self.assertIs(proc, done)
        self.assertEqual((runs, undos), (3, [1, 2]))

    def test_access_errors_are_found_in_text_and_bytes_in_any_case(self):
        for text in ("error: unable to write file 'a': Permission denied", "PERMISSION DENIED",
                     "fatal: unable to write new index file", "fatal: unable to write index file",
                     "error: Unable to write new index file"):
            self.assertTrue(denied(text), text)
            self.assertTrue(denied(text.encode("utf-8")), text)
        for text in ("fatal: not a git repository", "error: patch failed: a.txt:1", "", "unable to write file x",
                     bytes([255, 254])):
            self.assertFalse(denied(text), text)

    def test_undo_removes_a_half_clone_and_aborts_an_am(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            half = base / "half"
            (half / ".git").mkdir(parents=True)
            undo_failed(["clone", "--quiet", "origin", str(half)], base)
            self.assertFalse(half.exists())
            kept = base / "kept"
            kept.mkdir()
            undo_failed(["checkout", "--quiet", str(kept)], base)
            self.assertTrue(kept.is_dir())

            repo = base / "repo"
            repo.mkdir()
            git(["init", "--quiet"], repo)
            (repo / "a.txt").write_text("one\n", encoding="utf-8")
            git(["add", "-A"], repo)
            git(["commit", "--quiet", "-m", "one"], repo)
            (repo / "a.txt").write_text("two\n", encoding="utf-8")
            git(["commit", "--quiet", "-am", "two"], repo)
            git(["format-patch", "--quiet", "-1", "-o", str(base / "patches")], repo)
            git(["reset", "--quiet", "--hard", "HEAD~1"], repo)
            (repo / "a.txt").write_text("other\n", encoding="utf-8")
            git(["commit", "--quiet", "-am", "other"], repo)
            patch = next((base / "patches").iterdir())
            failed = subprocess.run(["git", "am", "--quiet", str(patch)], cwd=repo, env=GIT_ENV,
                                    stdin=subprocess.DEVNULL, capture_output=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertTrue((repo / ".git" / "rebase-apply").is_dir())
            (repo / "a.txt").write_text("half applied\n", encoding="utf-8")
            undo_failed(["-c", "user.name=x", "am", "--quiet", str(patch)], repo)
            self.assertFalse((repo / ".git" / "rebase-apply").exists())
            self.assertEqual((repo / "a.txt").read_text(encoding="utf-8"), "other\n")
            self.assertEqual(git(["status", "--porcelain"], repo), "")

    def test_undo_aborts_an_am_on_a_machine_without_a_git_identity(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            git(["init", "--quiet"], repo)
            (repo / "a.txt").write_text("one\n", encoding="utf-8")
            git(["add", "-A"], repo)
            git(["commit", "--quiet", "-m", "one"], repo)
            (repo / "a.txt").write_text("two\n", encoding="utf-8")
            git(["commit", "--quiet", "-am", "two"], repo)
            git(["format-patch", "--quiet", "-1", "-o", str(base / "patches")], repo)
            git(["reset", "--quiet", "--hard", "HEAD~1"], repo)
            (repo / "a.txt").write_text("other\n", encoding="utf-8")
            git(["commit", "--quiet", "-am", "other"], repo)
            patch = next((base / "patches").iterdir())
            failed = subprocess.run(["git", "am", "--quiet", str(patch)], cwd=repo, env=GIT_ENV,
                                    stdin=subprocess.DEVNULL, capture_output=True)
            self.assertNotEqual(failed.returncode, 0)
            empty = base / "empty.gitconfig"
            empty.write_text("", encoding="utf-8")
            anonymous = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_AUTHOR_", "GIT_COMMITTER_"))}
            anonymous.update({"GIT_CONFIG_GLOBAL": str(empty), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_COUNT": "1",
                              "GIT_CONFIG_KEY_0": "user.useConfigOnly", "GIT_CONFIG_VALUE_0": "true"})
            root = str(Path(__file__).resolve().parents[1])
            existing = anonymous.get("PYTHONPATH")
            anonymous["PYTHONPATH"] = f"{root}{os.pathsep}{existing}" if existing else root
            script = ("import sys; from pathlib import Path; "
                      "from lightjob.judge import undo_failed; "
                      "undo_failed(['am', '--quiet', sys.argv[1]], Path(sys.argv[2]))")
            undone = subprocess.run([sys.executable, "-c", script, str(patch), str(repo)],
                                    env=anonymous, stdin=subprocess.DEVNULL, capture_output=True, text=True)
            self.assertEqual(undone.returncode, 0, undone.stderr)
            self.assertFalse((repo / ".git" / "rebase-apply").exists())
            self.assertEqual((repo / "a.txt").read_text(encoding="utf-8"), "other\n")

    def test_undo_of_an_am_removes_files_its_patches_create(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            git(["init", "--quiet"], repo)
            (repo / "a.txt").write_text("one\n", encoding="utf-8")
            git(["add", "-A"], repo)
            git(["commit", "--quiet", "-m", "one"], repo)
            (repo / "a.txt").write_text("two\n", encoding="utf-8")
            (repo / "new").mkdir()
            (repo / "new" / "b.txt").write_text("born\n", encoding="utf-8")
            git(["add", "-A"], repo)
            git(["commit", "--quiet", "-m", "two"], repo)
            git(["format-patch", "--quiet", "-1", "-o", str(base / "patches")], repo)
            git(["reset", "--quiet", "--hard", "HEAD~1"], repo)
            patch = next((base / "patches").iterdir())
            self.assertEqual(created_paths(patch), ["new/b.txt"])
            (repo / "new").mkdir()
            (repo / "new" / "b.txt").write_text("left from a failed attempt\n", encoding="utf-8")
            (repo / "keep.txt").write_text("untracked and kept\n", encoding="utf-8")
            failed = subprocess.run(["git", "am", "--quiet", str(patch)], cwd=repo, env=GIT_ENV,
                                    stdin=subprocess.DEVNULL, capture_output=True, text=True)
            self.assertIn("already exists in working directory", failed.stderr)
            undo_failed(["am", "--quiet", str(patch)], repo)
            self.assertFalse((repo / "new" / "b.txt").exists())
            self.assertTrue((repo / "keep.txt").is_file())
            git(["am", "--quiet", str(patch)], repo)
            self.assertEqual((repo / "new" / "b.txt").read_text(encoding="utf-8"), "born\n")
