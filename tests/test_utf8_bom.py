import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

from lightjob import context, lint, mutants
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import FENCE, git

BOM = b"\xef\xbb\xbf"


def make_repo(folder, files):
    repo = folder / "repo"
    repo.mkdir(parents=True)
    git(["init", "--quiet"], repo)
    git(["config", "core.autocrlf", "false"], repo)
    for name, data in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    git(["add", "-A"], repo)
    git(["commit", "--quiet", "-m", "base"], repo)
    return repo, git(["rev-parse", "HEAD"], repo)


class Utf8BomTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.spec_text = "\n".join([
            "# BOM job",
            "",
            "## Requirements",
            "",
            "R1: `greet_user` returns 1.",
            "",
            FENCE + "lightjob-scope",
            "src/mod.py",
            FENCE,
            "",
            FENCE + "lightjob-context",
            "src/mod.py#greet_user",
            FENCE,
            "",
            FENCE + "lightjob-gate",
            "python -m unittest discover -s tests -q",
            FENCE,
            "",
        ])
        cls.spec_bytes = BOM + cls.spec_text.encode("utf-8")
        cls.repo, cls.commit = make_repo(root, {
            "mod.py": BOM + b"def greet():\n    return 1\n",
            "plain.py": b"def greet():\n    return 1\n",
            "double.py": BOM + BOM + b"x = 1\n",
            "src/mod.py": BOM + b"def greet_user():\n    return 1\n",
            "src/bad.txt": BOM + b"ok\xff\n",
            "tests/test_mod.py": BOM + (
                b"import unittest\n"
                b"from src.mod import greet_user\n"
                b"class T(unittest.TestCase):\n"
                b"    def test_greet(self):\n"
                b"        self.assertEqual(greet_user(), 1)\n"
            ),
            "docs/spec.md": cls.spec_bytes,
        })

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_context_resolve_strips_single_leading_bom(self):
        self.assertEqual(context.resolve(self.repo, self.commit, "mod.py#greet"), "def greet():\n    return 1")
        self.assertEqual(context.resolve(self.repo, self.commit, "mod.py:1-2"), "def greet():\n    return 1")
        self.assertEqual(context.resolve(self.repo, self.commit, "plain.py#greet"), "def greet():\n    return 1")
        self.assertEqual(context.resolve(self.repo, self.commit, "double.py:1-1"), "\ufeffx = 1")

    def test_lint_bom_spec_and_source_clean(self):
        self.assertEqual(lint.lint(self.repo, self.commit, "docs/spec.md", self.spec_bytes), [])
        self.assertEqual(lint.lint(self.repo, self.commit, "docs/spec.md", self.spec_text.encode("utf-8")), [])

    def test_lint_tree_read_and_warnings_decode_bom_and_replace_errors(self):
        tree = lint.Tree(self.repo, self.commit)
        try:
            texts = tree.read(["src/mod.py", "src/bad.txt", "docs/spec.md"])
            self.assertEqual(texts["src/mod.py"], "def greet_user():\n    return 1\n")
            self.assertEqual(texts["src/bad.txt"], "ok\ufffd\n")
            self.assertFalse(texts["docs/spec.md"].startswith("\ufeff"))
            bad_spec = BOM + self.spec_text.encode("utf-8") + b"\xff\n"
            found = lint.warnings(tree, "docs/spec.md", bad_spec)
            self.assertEqual([w["code"] for w in found], ["uncommitted"])
        finally:
            tree.close()

    def test_mutants_file_mutants_bom_compiles_and_hashes_raw_bytes(self):
        raw = BOM + b"FLAG = True\ndef greet():\n    return 1\n"
        found = mutants.file_mutants("mod.py", raw, {1, 3})
        self.assertTrue(found)
        self.assertEqual({m.line for m in found}, {1, 3})
        expected_sha = hashlib.sha256(raw).hexdigest()
        stripped_sha = hashlib.sha256(raw[len(BOM):]).hexdigest()
        self.assertNotEqual(expected_sha, stripped_sha)
        for mutant in found:
            self.assertTrue(mutants.compiles(mutant))
            self.assertFalse(mutant.source.startswith("\ufeff"))
            self.assertEqual(mutant.sha256, expected_sha)
        self.assertEqual(mutants.file_mutants("bad.py", BOM + b"\xff", {1}), [])
