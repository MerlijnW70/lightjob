import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import ROOT, load_tests

LINKED_TESTS = ["test_server.JudgeAnswerTests.test_passing_judge_answer", "test_compact_resume_prune", "test_state_dir",
                "test_mutants.MutantUnitTests.test_monitoring_and_settrace_give_the_same_coverage",
                "test_drafts_pause.PostTests.test_a_draft_that_cannot_be_removed_is_named"]
RUN_TESTS = "import unittest; unittest.main(module=None, argv=['unittest', *sys.argv[1:]])"
FOLDERS = """import json, tempfile
found = [tempfile.gettempdir()]
import test_lightjob
print(json.dumps([*found, tempfile.gettempdir(), str(test_lightjob.Path(test_lightjob.CACHE_ROOT.name).parent)]))
"""
IDENTITY = """import json, os, subprocess
import test_lightjob
def git(env, *args):
    done = subprocess.run(["git", *args], cwd=sys.argv[1], env=env, capture_output=True, text=True)
    return [done.returncode, done.stdout.strip()]
git(None, "init", "--quiet")
found = [[git(env, "config", *key.split()) for key in ("user.name", "user.email", "core.autocrlf",
          "--type=bool user.useConfigOnly")] for env in (None, test_lightjob.GIT_ENV)]
commit = ["commit", "--quiet", "--allow-empty", "-m", "one"]
found += [git(None, *commit)[0] != 0, git(None, "-c", "user.name=a", "-c", "user.email=a@b", *commit)[0]]
print(json.dumps(found))
"""


def child(code, *args, **env):
    paths = [str(ROOT), str(ROOT / "tests")]
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "XDG_")) and k != "EMAIL"}
    return subprocess.run([sys.executable, "-c", f"import sys; sys.path[:0] = {paths!r}\n{code}", *args], cwd=ROOT,
                          env={**clean, "GIT_CONFIG_NOSYSTEM": "1", **env}, stdin=subprocess.DEVNULL,
                          capture_output=True, encoding="utf-8", errors="replace")


def unsafe_modules(folder):
    trees = {path.stem: ast.parse(path.read_text(encoding="utf-8")) for path in Path(folder).glob("*.py")}

    def imported(nodes):
        return {alias.name for node in nodes if isinstance(node, ast.Import) for alias in node.names} | {
            node.module for node in nodes if isinstance(node, ast.ImportFrom)}

    safe, size = {"test_lightjob"}, 0
    while len(safe) > size:
        size = len(safe)
        safe |= {name for name, tree in trees.items() if imported(tree.body) & safe}
    return sorted(name for name, tree in trees.items()
                  if name not in safe and "tempfile" in imported(list(ast.walk(tree))))


class SuiteEnvironmentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)

    def linked_folder(self):
        real, link = self.base / "real", self.base / "link"
        real.mkdir()
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(real), str(link))
            self.addCleanup(os.rmdir, link)
        else:
            link.symlink_to(real)
            self.addCleanup(link.unlink)
        return str(real), {**dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(link)), "HOME": str(self.base),
                           "USERPROFILE": str(self.base)}

    def load_with(self, text):
        home, repo = self.base / "home", self.base / "repo"
        for folder in (home, repo):
            folder.mkdir(exist_ok=True)
        (home / ".gitconfig").write_bytes(text)
        done = child(IDENTITY, str(repo), HOME=str(home), USERPROFILE=str(home))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([path.name for path in home.iterdir()], [".gitconfig"])
        return json.loads(done.stdout), (home / ".gitconfig").read_bytes()

    def test_e1_tests_pass_in_a_linked_temporary_folder_without_a_git_name(self):
        env = self.linked_folder()[1]
        autocrlf = subprocess.run(["git", "config", "--get", "core.autocrlf"], cwd=self.base, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True).stdout.strip() or "false"
        (self.base / ".gitconfig").write_text(f"[core]\n\tautocrlf = {autocrlf}\n", encoding="utf-8")
        done = child(RUN_TESTS, *LINKED_TESTS, **env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertRegex(done.stderr, r"Ran [1-9]\d* tests")

    def test_r3_loading_the_suite_uses_the_real_temporary_folder(self):
        real, env = self.linked_folder()
        done = child(FOLDERS, **env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), [env["TMPDIR"], real, real])

    def test_e2_the_users_name_is_hidden_and_autocrlf_is_kept(self):
        user = b"[user]\n\tname = Real User\n\temail = real@example.invalid\n"
        for extra, autocrlf in ((b"[core]\n\tautocrlf = input\n", [0, "input"]), (b"", [1, ""])):
            with self.subTest(autocrlf=autocrlf):
                config = [[1, ""], [1, ""], autocrlf, [0, "true"]]
                self.assertEqual(self.load_with(user + extra)[0], [config, config, True, 0])

    def test_e3_the_users_file_keeps_its_bytes(self):
        text = b"# mine\r\n[user]\r\n  name = Real User\r\n  email = real@example.invalid\n[core]\n autocrlf = false"
        self.assertEqual(self.load_with(text)[1], text)

    def test_e4_a_module_that_uses_tempfile_without_the_suite_is_named(self):
        self.assertEqual(unsafe_modules(ROOT / "tests"), [])
        for name, text in (("test_lightjob", "import tempfile"), ("test_alone", "import os, tempfile"),
                           ("test_named", "from tempfile import mkdtemp"), ("test_plain", "import os"),
                           ("test_late", "import tempfile\ndef load():\n    import test_lightjob"),
                           ("test_inner", "def make():\n    import tempfile"), ("test_near", "import test_lightjob"),
                           ("test_far", "import tempfile\nfrom test_near import x"), ("test_of", "import test_alone")):
            (self.base / f"{name}.py").write_text(text, encoding="utf-8")
        self.assertEqual(unsafe_modules(self.base), ["test_alone", "test_inner", "test_late", "test_named"])


if __name__ == "__main__":
    unittest.main()
