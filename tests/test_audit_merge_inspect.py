import errno
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lightjob import inspecting, merging
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fast_prune import Own


def completed(returncode=0, stdout=b"", stderr=b""):
    return subprocess.CompletedProcess(["git"], returncode, stdout, stderr)


class RemoveTreeTests(unittest.TestCase):
    def test_removes_readonly_files_and_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "tree"
            sub = root / "sub"
            sub.mkdir(parents=True)
            item = sub / "ro.txt"
            item.write_text("data", encoding="utf-8")
            if os.name == "nt":
                os.chmod(item, stat.S_IREAD)
            else:
                os.chmod(item, 0o444)
                os.chmod(sub, 0o555)
            seen = []
            real_chmod = os.chmod

            def track_chmod(target, mode):
                seen.append((target, mode))
                return real_chmod(target, mode)

            try:
                with mock.patch("lightjob.merging.os.chmod", side_effect=track_chmod):
                    result = merging.remove_tree(root)
            finally:
                if os.name != "nt" and sub.exists():
                    real_chmod(sub, stat.S_IRWXU)
                if item.exists():
                    real_chmod(item, stat.S_IWUSR)
            self.assertIsNone(result)
            self.assertFalse(root.exists())
            if os.name == "nt":
                self.assertEqual(len(seen), 1)
                self.assertTrue(seen[0][0].endswith("ro.txt") and seen[0][1] == stat.S_IWUSR)
            else:
                self.assertEqual(len(seen), 2)
                self.assertTrue(seen[0][0].endswith("sub") and seen[0][1] == stat.S_IRWXU)
                self.assertTrue(seen[1][0].endswith("ro.txt") and seen[1][1] == stat.S_IWUSR)

    def test_skips_chmod_for_writable_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "tree"
            root.mkdir()
            (root / "link").write_text("x", encoding="utf-8")
            with mock.patch("lightjob.merging.os.chmod") as chmod_mock:
                result = merging.remove_tree(root)
            self.assertIsNone(result)
            chmod_mock.assert_not_called()

    def test_catches_chmod_permission_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "tree"
            root.mkdir()
            item = root / "file.txt"
            item.write_text("x", encoding="utf-8")
            if os.name == "nt":
                os.chmod(item, stat.S_IREAD)
            else:
                os.chmod(item, 0o444)
                os.chmod(root, 0o555)
            denied = mock.Mock(side_effect=PermissionError(errno.EACCES, "denied chmod"))
            try:
                with mock.patch("lightjob.merging.os", Own(os, chmod=denied)):
                    result = merging.remove_tree(root)
                self.assertTrue(result.startswith(f"cannot remove {root}: "), result)
                self.assertIn("denied chmod", result)
            finally:
                if os.name != "nt":
                    os.chmod(root, stat.S_IRWXU)
                os.chmod(item, stat.S_IWUSR)

    def test_retry_remove_posix_and_directory_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            sub = Path(tmp) / "sub"
            nested = sub / "dir"
            nested.mkdir(parents=True)
            item = sub / "f.txt"
            item.write_text("x", encoding="utf-8")
            sub_s, nested_s, item_s = str(sub), str(nested), str(item)
            missing_s = str(Path(tmp) / "missing" / "f.txt")
            retried = []
            with mock.patch("lightjob.merging.os.name", "posix"), \
                 mock.patch("lightjob.merging.os.chmod") as chmod_mock:
                merging._retry_remove(retried.append, item_s, PermissionError("ro"))
                self.assertEqual(chmod_mock.call_args_list, [
                    mock.call(sub_s, stat.S_IRWXU),
                    mock.call(item_s, stat.S_IWUSR),
                ])
                chmod_mock.reset_mock()
                merging._retry_remove(retried.append, nested_s, PermissionError("ro"))
                self.assertEqual(chmod_mock.call_args_list, [
                    mock.call(sub_s, stat.S_IRWXU),
                    mock.call(nested_s, stat.S_IRWXU),
                ])
                chmod_mock.reset_mock()
                merging._retry_remove(retried.append, missing_s, PermissionError("ro"))
                self.assertEqual(chmod_mock.call_args_list, [mock.call(missing_s, stat.S_IWUSR)])
            with mock.patch("lightjob.merging.os.name", "nt"), \
                 mock.patch("lightjob.merging.os.chmod") as chmod_mock:
                merging._retry_remove(retried.append, nested_s, PermissionError("ro"))
                self.assertEqual(chmod_mock.call_args_list, [mock.call(nested_s, stat.S_IRWXU)])
            self.assertEqual(retried, [item_s, nested_s, missing_s, nested_s])

    def test_skips_upfront_os_walk(self):
        with mock.patch("lightjob.merging.os.walk", side_effect=AssertionError("os.walk called")), \
             mock.patch("lightjob.merging.shutil.rmtree") as rmtree_mock:
            self.assertIsNone(merging.remove_tree("demo"))
        rmtree_mock.assert_called_once()

    def test_catches_rmtree_os_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "tree"
            root.mkdir()
            with mock.patch("lightjob.merging.shutil.rmtree", side_effect=OSError("busy")):
                self.assertEqual(merging.remove_tree(root), f"cannot remove {root}: busy")


class RestoreTests(unittest.TestCase):
    def test_empty_touched_aborts_without_touching_dirty_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            dirty = repo / "tracked.txt"
            dirty.write_text("dirty\n", encoding="utf-8")
            with mock.patch("lightjob.merging.run_git", return_value=completed()) as git_mock, \
                 mock.patch("lightjob.merging.read") as read_mock:
                merging.restore(repo, "head123", [])
            git_mock.assert_called_once_with(["am", "--abort"], repo)
            read_mock.assert_not_called()
            self.assertEqual(dirty.read_text(encoding="utf-8"), "dirty\n")

    def test_nonempty_touched_checks_out_tracked_and_unlinks_untracked(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            untracked = repo / "new.txt"
            untracked.write_text("temp\n", encoding="utf-8")
            with mock.patch("lightjob.merging.run_git", return_value=completed()) as git_mock, \
                 mock.patch("lightjob.merging.read", return_value="tracked.txt\0") as read_mock:
                merging.restore(repo, "head123", ["tracked.txt", "new.txt"])
            read_mock.assert_called_once_with(
                ["ls-tree", "-r", "-z", "--name-only", "head123", "--", "tracked.txt", "new.txt"], repo)
            self.assertEqual(git_mock.call_args_list, [
                mock.call(["am", "--abort"], repo),
                mock.call(["checkout", "head123", "--", "tracked.txt"], repo),
            ])
            self.assertFalse(untracked.exists())


class ApplyToRepoTests(unittest.TestCase):
    def run_mismatch(self, reset_proc):
        repo = Path("repo")
        record = {"base": "head123", "head": "head123", "merged": False}

        def fake_run_git(args, cwd):
            if "reset" in args:
                return reset_proc
            return completed(0)

        with mock.patch("lightjob.merging.look", return_value=("head123", None, [])), \
             mock.patch("lightjob.merging.split_dirty", return_value=([], [])), \
             mock.patch("lightjob.merging.apply_patches", return_value=completed(0)), \
             mock.patch("lightjob.merging.read", return_value="newhead\nbadtree"), \
             mock.patch("lightjob.merging.run_git", side_effect=fake_run_git) as git_mock:
            error = merging.apply_to_repo(repo, "goodtree", ["a.py"], [Path("0001.patch")], record)
        return error, record, git_mock

    def test_tree_mismatch_reports_reset_failure(self):
        error, record, git_mock = self.run_mismatch(completed(128, stderr=b"fatal: cannot keep\n"))
        self.assertIn("badtree", error)
        self.assertIn("goodtree", error)
        self.assertIn("git reset --keep head123 failed: fatal: cannot keep", error)
        self.assertNotIn("was undone", error)
        self.assertFalse(record["merged"])
        self.assertEqual(record["head"], "head123")
        git_mock.assert_any_call(["reset", "--quiet", "--keep", "head123"], Path("repo"))

    def test_tree_mismatch_reports_undone_when_reset_succeeds(self):
        error, record, _ = self.run_mismatch(completed(0))
        self.assertEqual(error, "the tree of repo HEAD badtree differs from the tested tree goodtree; "
                                "the apply was undone")
        self.assertFalse(record["merged"])
        self.assertEqual(record["head"], "head123")


class SplitSectionsTests(unittest.TestCase):
    def test_unquote_path_handles_escapes_octals_and_edges(self):
        self.assertEqual(inspecting.unquote_path("b/plain.py"), "b/plain.py")
        self.assertEqual(inspecting.unquote_path('""'), "")
        self.assertEqual(inspecting.unquote_path('"'), '"')
        self.assertEqual(inspecting.unquote_path('"abc'), '"abc')
        self.assertEqual(inspecting.unquote_path('abc"'), 'abc"')
        self.assertEqual(inspecting.unquote_path(r'"b/\a\b\f\n\r\t\v\\\"end"'), 'b/\a\b\f\n\r\t\v\\"end')
        self.assertEqual(inspecting.unquote_path(r'"b/caf\303\251.py"'), "b/café.py")
        self.assertEqual(inspecting.unquote_path(r'"b/a\\tb.py"'), "b/a\\tb.py")

    def test_strip_side_prefixes(self):
        self.assertEqual(inspecting.strip_side("b/app.py", "b/"), "app.py")
        self.assertEqual(inspecting.strip_side("/dev/null", "b/"), "")
        self.assertEqual(inspecting.strip_side("b/", "b/"), "")

    def test_quoted_space_and_escaped_paths(self):
        patch = (
            "From abc Mon Sep 17 00:00:00 2001\n\n"
            'diff --git "a/dir/has space.py" "b/dir/has space.py"\n'
            '--- "a/dir/has space.py"\n'
            '+++ "b/dir/has space.py"\n'
            "@@ -1 +1 @@\n-old\n+new\n"
            'diff --git "a/q\\"t\\t\\303\\251.py" "b/q\\"t\\t\\303\\251.py"\n'
            "new file mode 100644\n"
            'diff --git a/old.py "b/new space.py"\n'
            "similarity index 100%\n"
            'diff --git "a/old space.py" b/new.py\n'
            "similarity index 100%\n"
        )
        sections = inspecting.split_sections(patch)
        self.assertEqual([path for path, _ in sections], ["dir/has space.py", 'q"t\té.py', "new space.py", "new.py"])

    def test_path_containing_b_slash_uses_header_fallback(self):
        patch = (
            "From abc Mon Sep 17 00:00:00 2001\n\n"
            "diff --git a/x b/y.py b/x b/y.py\n"
            "--- a/x b/y.py\t\n"
            "+++ b/x b/y.py\t\n"
            "@@ -1 +1 @@\n-1\n+2\n"
            "diff --git a/old.py b/x b/z.py\n"
            "--- a/old.py\n"
            "+++ b/x b/z.py\n"
            "@@ -1 +1 @@\n-1\n+2\n"
            "diff --git a/x b/del.py b/x b/del.py\n"
            "--- a/x b/del.py\n"
            "+++ /dev/null\n"
            "@@ -1 +0,0 @@\n-1\n"
        )
        sections = inspecting.split_sections(patch)
        self.assertEqual([path for path, _ in sections], ["x b/y.py", "x b/z.py", "x b/del.py"])

    def test_skips_malformed_sections_and_ignores_hunk_body_headers(self):
        patch = (
            "From abc Mon Sep 17 00:00:00 2001\n\n"
            "diff --git malformed\n"
            "index 000..111 100644\n"
            "@@ -1 +1 @@\n"
            "+++ b/fake.py\n"
            'diff --git "a/x.py" "c/bad.py"\n'
            "+++ b/recovered.py\n"
            "@@ -1 +1 @@\n-a\n+b\n"
            "diff --git a/plain.py b/plain.py\n"
            "--- a/plain.py\n"
            "+++ b/plain.py\n"
            "@@ -1 +1 @@\n-a\n+b\n"
            "diff --git a/mode_only.py b/mode_only.py\n"
            "old mode 100644\n"
            "new mode 100755\n"
        )
        sections = inspecting.split_sections(patch)
        self.assertEqual([path for path, _ in sections], ["recovered.py", "plain.py", "mode_only.py"])


if __name__ == "__main__":
    unittest.main()
