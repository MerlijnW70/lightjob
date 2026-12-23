import ast
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from lightjob import judge, merging
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fast_prune import Own


ROOT = Path(__file__).resolve().parent.parent / "lightjob"


class NoWindowTests(unittest.TestCase):
    def test_helpers_on_windows_and_posix(self):
        with mock.patch("lightjob.judge.os", Own(os, name="posix")):
            self.assertEqual(judge.no_window(), {})
            self.assertEqual(judge.group_options(), {"start_new_session": True})
        if os.name == "nt":
            self.assertEqual(judge.no_window(), {"creationflags": subprocess.CREATE_NO_WINDOW})
            self.assertEqual(
                judge.group_options(),
                {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW},
            )

    def test_every_subprocess_call_passes_window_options(self):
        missing = []
        for path in sorted(ROOT.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                if not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
                        and func.value.id == "subprocess" and func.attr in ("run", "Popen")):
                    continue
                if not any(kw.arg is None for kw in node.keywords):
                    missing.append(f"{path.name}:{node.lineno}")
        self.assertEqual(missing, [])

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_git_and_merge_pass_create_no_window(self):
        seen = []

        def fake_run(*args, **kwargs):
            seen.append(kwargs.get("creationflags", 0))
            return subprocess.CompletedProcess(args[0], 0, stdout="", stderr="")

        with mock.patch("lightjob.judge.subprocess", Own(subprocess, run=fake_run)):
            judge.git(["status"], cwd=ROOT.parent)
            judge.git_probe(["status"], cwd=ROOT.parent)
        with mock.patch("lightjob.merging.subprocess", Own(subprocess, run=fake_run)):
            merging.run_git(["status"], cwd=ROOT.parent)
        self.assertEqual(len(seen), 3)
        for flags in seen:
            self.assertTrue(flags & subprocess.CREATE_NO_WINDOW)


if __name__ == "__main__":
    unittest.main()
