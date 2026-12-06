import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import ROOT, git


def run_server(args, env_extra, home):
    env = {k: v for k, v in os.environ.items() if k != "LIGHTJOB_DIR"}
    env.update({"HOME": str(home), "USERPROFILE": str(home)})
    env.update(env_extra)
    commit = git(["log", "-1", "--format=%H", "--", "docs/spec-compact.md"], ROOT)
    post = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "job_post", "arguments": {
                "spec": "docs/spec-compact.md", "repo": str(ROOT), "commit": commit, "bounty": 1, "title": "state"}}}
    proc = subprocess.run([sys.executable, "-m", "lightjob", *args], cwd=ROOT, env=env,
                          input=(json.dumps(post) + "\n").encode("utf-8"),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    lines = proc.stdout.decode("utf-8").splitlines()
    return lines, proc.stderr.decode("utf-8").splitlines()


class StateDirTests(unittest.TestCase):
    def check(self, lines, errors, expected, source):
        self.assertEqual(len(lines), 1)
        answer = json.loads(lines[0])
        self.assertEqual(answer["jsonrpc"], "2.0")
        self.assertEqual(answer["id"], 1)
        self.assertFalse(answer["result"]["isError"])
        self.assertTrue((expected / "jobs" / "1" / "job.json").is_file())
        self.assertEqual(errors, [f"lightjob: state directory {expected} (from {source})"])

    def test_default_is_the_home_directory(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            home = Path(tmp).absolute() / "home"
            home.mkdir()
            lines, errors = run_server([], {}, home)
            self.check(lines, errors, home / ".lightjob", "home")
            self.assertEqual(sorted(p.name for p in home.iterdir()), [".lightjob"])

    def test_empty_environment_variable_is_ignored(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            home = Path(tmp).absolute() / "home"
            home.mkdir()
            lines, errors = run_server([], {"LIGHTJOB_DIR": ""}, home)
            self.check(lines, errors, home / ".lightjob", "home")

    def test_environment_variable_wins_over_home(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp).absolute()
            home = base / "home"
            home.mkdir()
            lines, errors = run_server([], {"LIGHTJOB_DIR": str(base / "env")}, home)
            self.check(lines, errors, base / "env", "LIGHTJOB_DIR")
            self.assertEqual(list(home.iterdir()), [])

    def test_dir_wins_over_environment_variable(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp).absolute()
            home = base / "home"
            home.mkdir()
            lines, errors = run_server(["--dir", str(base / "flag")], {"LIGHTJOB_DIR": str(base / "env")}, home)
            self.check(lines, errors, base / "flag", "--dir")
            self.assertFalse((base / "env").exists())
            self.assertEqual(list(home.iterdir()), [])

    def test_help_describes_the_default(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            out = subprocess.run([sys.executable, "-m", "lightjob", "--help"], cwd=ROOT,
                                 env={**os.environ, "HOME": tmp, "USERPROFILE": tmp, "COLUMNS": "400"},
                                 stdout=subprocess.PIPE, timeout=60).stdout.decode("utf-8")
        flat = " ".join(out.split())
        self.assertIn("LIGHTJOB_DIR", flat)
        self.assertIn("home directory", flat)

    def test_relative_dir_is_taken_from_the_working_directory(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            home = Path(tmp).absolute()
            env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "PYTHONPATH": str(ROOT)}
            proc = subprocess.run([sys.executable, "-m", "lightjob", "--dir", "rel"], cwd=home, env=env,
                                  input=b"", stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
            self.assertEqual(proc.stderr.decode("utf-8").splitlines(),
                             [f"lightjob: state directory {home / 'rel'} (from --dir)"])


if __name__ == "__main__":
    unittest.main()
