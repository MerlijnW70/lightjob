import io
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

from lightjob import judge
from lightjob.judge import comment_hits, deviation_lines, diff_stats, fenced_block, new_lines, parse_spec, shortcut_hits
from lightjob.store import LightjobError, sha256_file

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import FENCE, JobCase, git, load_tests, make_spec

LONE = b"x = 1\r# note\ry = 2\r"
PNG = b"\x89PNG\r\n\x1a\n\0\0\0\n# note\n"
WIDE = FENCE + "`"
WIDER = WIDE + "`"
GATE = FENCE + "lightjob-gate"


def write(root, files):
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def commit(repo, files):
    write(repo, files)
    git(["add", "-A"], repo)
    git(["commit", "--quiet", "-m", "work"], repo)


def make_tar(path, entries):
    with tarfile.open(path, "w") as tar:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


class ReadDiffTests(unittest.TestCase):
    def test_r1_plus_lines_belong_to_the_hunk_while_it_has_new_lines_left(self):
        cases = [
            (["+++ b/a.py", "@@ -0,0 +1,3 @@", "+++ 0", "+# note", "+x = 1", "+++ b/b.rs", "@@ -0,0 +1 @@",
              "+++ b/c.py", "+++ b/d.py", "@@ -0,0 +4 @@", "+y"],
             [("a.py", 1, None, False), ("a.py", 1, "++ 0", True), ("a.py", 2, "# note", True),
              ("a.py", 3, "x = 1", True), ("b.rs", 1, None, False), ("b.rs", 1, "++ b/c.py", True),
              ("d.py", 4, None, False), ("d.py", 4, "y", True)]),
            (["+++ b/a.py", "@@ -1,3 +5,3 @@", " a", "-gone", "+++ b/x", " c", "+++ b/b.py", "@@ -1 +1 @@", "+d"],
             [("a.py", 5, None, False), ("a.py", 5, "a", False), ("a.py", 6, "++ b/x", True), ("a.py", 7, "c", False),
              ("b.py", 1, None, False), ("b.py", 1, "d", True)]),
            (["+++ b/a.py", "@@ -1,2 +1,2 @@", "+a", "", "+++ b/b.py", "@@ -0,0 +1 @@", "+b"],
             [("a.py", 1, None, False), ("a.py", 1, "a", True), ("b.py", 1, None, False), ("b.py", 1, "b", True)]),
            (["+++ /dev/null", "@@ -1 +0,0 @@", "-x", "+++ b/b.py", "@@ -0,0 +1 @@", "+y"],
             [("b.py", 1, None, False), ("b.py", 1, "y", True)]),
            (["+++ b/a.py", "+x", "+++ b/b.py", "@@ -1,9 +7,9", "+++ b/c.py", "+y", "@@", "+z"],
             [("a.py", 0, "x", True), ("b.py", 7, None, False), ("c.py", 7, "y", True), ("c.py", 0, None, False),
              ("c.py", 0, "z", True)]),
        ]
        for lines, expected in cases:
            self.assertEqual(list(new_lines("\n".join(lines))), expected, lines)

    def test_r3_each_piece_between_lone_carriage_returns_is_a_line(self):
        diff = "+++ b/a.py\n@@ -1,3 +1,3 @@\n a\rb\r\n-old\r1\n-c\n+c\r# d\n+e\x0cf\r\n"
        self.assertEqual(list(new_lines(diff)), [
            ("a.py", 1, None, False), ("a.py", 1, "a", False), ("a.py", 1, "b", False), ("a.py", 2, "c", True),
            ("a.py", 2, "# d", True), ("a.py", 3, "e\x0cf", True)])
        self.assertEqual([(h["line"], h["text"]) for h in comment_hits(diff)], [(2, "# d")])
        self.assertEqual(diff_stats(diff), {"added": 3, "removed": 3, "total": 6})

    def test_r7_skip_constructs_without_a_decorator_sign(self):
        flagged = [
            ("raise unittest.SkipTest('x')", "unittest.SkipTest("),
            ("np = pytest.importorskip('numpy')", "pytest.importorskip("),
            ("slow = skipif(True)", "skipif("),
            ("pytestmark = pytest.mark.skip", "pytest.mark.skip"),
            ("marks = [mark.skipif]", "mark.skipif"),
            ("marks = [mark.xfail, 1]", "mark.xfail"),
        ]
        quiet = ["benchmark.skip = 1", "a = mark.skipped", "def skipif(a):", "SkipTest = 1", "a = 'mark.skip'"]
        for text in [*(text for text, _ in flagged), *quiet]:
            hits = shortcut_hits(f"+++ b/tests/test_a.py\n@@ -0,0 +1 @@\n+{text}")
            self.assertEqual([h["markers"] for h in hits], [[m] for t, m in flagged if t == text], text)
        self.assertEqual(shortcut_hits("+++ b/src/a.py\n@@ -0,0 +1 @@\n+a = mark.skip"), [])

    def test_r8_more_suffixes_are_scanned_for_comments(self):
        for suffix in (".tsx", ".jsx", ".mjs", ".cjs", ".cc", ".hpp", ".cs", ".kt", ".swift"):
            hits = comment_hits(f"+++ b/src/a{suffix}\n@@ -0,0 +1,2 @@\n+a = 1\n+// note")
            self.assertEqual([(h["line"], h["markers"]) for h in hits], [(2, ["comment"])], suffix)
        hits = comment_hits("+++ b/src/a.pyi\n@@ -0,0 +1,2 @@\n+'''Doc.'''\n+# note")
        self.assertEqual([(h["line"], h["markers"]) for h in hits], [(1, ["docstring"]), (2, ["comment"])])


class DeliveryDiffTests(unittest.TestCase):
    def test_r2_r3_binary_paths_are_shown_when_they_hold_text_or_code(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            repo = Path(tmp)
            git(["init", "--quiet"], repo)
            for key, value in (("core.autocrlf", "false"), ("diff.noprefix", "true"), ("color.ui", "always"),
                               ("diff.context", "0")):
                git(["config", key, value], repo)
            commit(repo, {"gone.txt": b"one\n", "keep.md": b"a\nb\nc\n"})
            base = git(["rev-parse", "HEAD"], repo)
            (repo / "gone.txt").unlink()
            commit(repo, {
                ".gitattributes": b"*.py -diff\n*.txt -diff\n", "keep.md": b"a\nb\nC\r\n", "a.py": LONE,
                "zero.pyi": b"\0\n", "zero.kt": b"\0\r\r\n", "late.txt": b"a" * 8000 + b"\0\n",
                "early.txt": b"a" * 7999 + b"\0\n", "[ab].txt": b"set\n", "a.txt": b"plain\r\n",
                "\u00e9.txt": b"name\n", "pic.png": PNG})
            diff = judge.delivery_diff(repo, base)
            with self.assertRaisesRegex(LightjobError, r"^git diff .* nope HEAD failed in .*: fatal: "):
                judge.delivery_diff(repo, "nope")
        added = {}
        for path, line_no, text in judge.added_lines(diff):
            added.setdefault(path, []).append((line_no, text))
        self.assertEqual(added, {
            ".gitattributes": [(1, "*.py -diff"), (2, "*.txt -diff")], "keep.md": [(3, "C")],
            "a.py": [(1, "x = 1"), (1, "# note"), (1, "y = 2")], "zero.pyi": [(1, "\0")], "zero.kt": [(1, "\0")],
            "late.txt": [(1, "a" * 8000 + "\0")], "[ab].txt": [(1, "set")], "a.txt": [(1, "plain")],
            "\u00e9.txt": [(1, "name")]})
        self.assertIn("+x = 1\r# note\ry = 2\n", diff)
        self.assertIn("--- a/keep.md\n+++ b/keep.md\n@@ -1,3 +1,3 @@\n a\n b\n-c\n+C\n", diff)
        self.assertIn("Binary files /dev/null and b/pic.png differ\n", diff)
        self.assertNotIn("\n-one\n", diff)


class NotesAndSpecTests(unittest.TestCase):
    def test_r6_e7_sub_headings_stay_in_the_deviations_section(self):
        cases = [
            ("## Deviations\n### R3\nNot built.\n", ["R3: Not built."]),
            ("## Deviations\n### R3\nnone\n", []),
            ("## Deviations\nR1: top\n### R3\n\n- Not built.\n  because\n- Late.\n### R4 dropped\n### R5 ##\n#### Why\n"
             "Text\n## Next\nB\n",
             ["R1: top", "R3: - Not built. because", "R3: - Late.", "R4 dropped", "R5", "Why: Text"]),
            ("### Deviations\n#### None\n#### R2\n  x\n### End\n#### R9\ny\n", ["R2: x"]),
            ("# Deviations\n## R1\n# Deviations\nR2: y\n## \nR4: z\n", ["R1", "R2: y", "R4: z"]),
            (f"## Deviations\nR1: x\n{FENCE}sh\n# text\n{FENCE}\n## End\nz\n",
             ["R1: x", FENCE + "sh", "# text", FENCE]),
            (f"## Deviations\n{WIDE}\n{FENCE}\n# a\n{WIDE} b\n# c\n~~~~\n{WIDER}\n## End\nz\n",
             [WIDE, FENCE, "# a", WIDE + " b", "# c", "~~~~", WIDER]),
            (f"## Deviations\n{FENCE}x{FENCE} inline\n## End\nz\n", [f"{FENCE}x{FENCE} inline"]),
        ]
        for notes, expected in cases:
            self.assertEqual(deviation_lines(notes), expected, notes)

    def test_r6_e8_a_broken_fence_does_not_hide_the_section(self):
        section = f"## Deviations\nR3: not built.\n## Gate\n{FENCE}\nrun\n{FENCE}\n"
        cases = [
            (f"# Notes\n{FENCE}\nx\n{section}", ["R3: not built."]),
            (f"# Notes\n{FENCE}\n{GATE}\nx\n{FENCE}\n{FENCE}\n{section}", ["R3: not built."]),
            (f"## Deviations\nR3: not built.\n{FENCE}\n# run\n{FENCE}\nR4: late.\n## Gate\nz\n",
             ["R3: not built.", FENCE, "# run", FENCE, "R4: late."]),
            (f"~~~\n## Deviations\nR1: a\n{FENCE}\n### Deviations\n## Deviations\nR2: b\n### R3\nc\n# End\nz\n",
             ["R1: a", FENCE, "### Deviations", "R2: b", "R3: c"]),
        ]
        for notes, expected in cases:
            self.assertEqual(deviation_lines(notes), expected, notes)

    def test_r9_a_block_inside_a_fence_of_more_backticks_is_skipped(self):
        real = [GATE, "outer", FENCE]
        cases = [
            ([WIDE + "markdown", GATE, "inner", FENCE, WIDE, *real], ["outer"]),
            ([WIDE, GATE, "inner", WIDE, *real], ["outer"]),
            ([WIDER, WIDE, GATE, "inner", FENCE, WIDER], None),
            ([FENCE + "text", *real], ["outer"]),
            ([FENCE + "text", WIDE, FENCE, *real], ["outer"]),
            (["~~~~", *real, "~~~~"], ["outer"]),
            ([GATE, "open"], None),
        ]
        for lines, expected in cases:
            self.assertEqual(fenced_block("\r\n".join(lines), "lightjob-gate"), expected, lines)

    def test_r9_a_timeout_that_is_not_finite_is_refused(self):
        for value in ("inf", "nan", "1e999", "-inf", "0", "x"):
            with self.assertRaises(LightjobError) as caught:
                parse_spec(make_spec([f"timeout: {value}", "x"]))
            self.assertEqual(str(caught.exception),
                             f"the gate line 'timeout: {value}' must give a positive number of seconds")
        self.assertEqual(parse_spec(make_spec(["timeout: 0.5", "x"])).timeout, 0.5)

    def test_r5_patches_are_listed_in_the_order_they_are_applied(self):
        with tempfile.TemporaryDirectory() as tmp:
            entries = [("patches/more/0002-b.patch", b"2"), ("patches/0001-a.patch", b"1"), ("notes.md", b"N\xff"),
                       ("patches\\0003-c.patch", b"3"), ("patches/a.txt", b"no"), ("other/0004.patch", b"no")]
            tar = make_tar(Path(tmp) / "a.tar", entries)
            self.assertEqual(judge.delivered_patches(tar), [
                ("patches/0001-a.patch", b"1"), ("patches/more/0002-b.patch", b"2"), ("patches/0003-c.patch", b"3")])
            patches, notes = judge.unpack_delivery(tar, Path(tmp))
            self.assertEqual([(p.name, p.read_bytes()) for p in patches],
                             [("0000.patch", b"1"), ("0001.patch", b"2"), ("0002.patch", b"3")])
            self.assertEqual(notes, "N\ufffd")
            self.assertEqual(judge.unpack_delivery(make_tar(Path(tmp) / "b.tar", []), Path(tmp)), ([], ""))


class ScanCase(JobCase):
    gate_lines = ["max-diff: 1", "mutants: off", "python -c pass"]

    def setUp(self):
        super().setUp()
        git(["config", "core.autocrlf", "false"], self.repo)
        write(self.repo, {"docs/spec.md": self.spec_text().encode("utf-8")})
        self.job = self.app.post("docs/spec.md", str(self.repo), self.commit, 10, "bytes")["id"]

    def send(self, *rounds):
        worker = self.base / "mine"
        judge.fresh_clone(str(self.repo), self.commit, worker)
        for files in rounds:
            commit(worker, files)
        out = self.base / "out"
        git(["format-patch", "--quiet", "--binary", f"{self.commit}..HEAD", "-o", str(out / "patches")], worker)
        write(out, {"notes.md": b"# Notes\n"})
        for index, patch in enumerate(sorted((out / "patches").iterdir())):
            folder = patch.parent / "more" if index else patch.parent
            folder.mkdir(exist_ok=True)
            patch.rename(folder / f"000{index + 1}-{'ab'[index]}.patch")
        return self.app.deliver(self.job, str(out))["delivery"]

    def judged(self, files):
        self.send(files)
        report = self.app.judge(self.job)
        self.assertTrue(report["checks"]["gate"]["passed"], report["checks"])
        items = [(i["kind"], i["file"], i["line"], i["text"]) for i in report["open_items"]]
        return items, report["checks"]


class JudgedScanTests(ScanCase):
    def test_e1_a_line_that_looks_like_a_header_does_not_end_the_scan(self):
        items, checks = self.judged({"src/b.py": b"++ 0\n# note\nx = 1\n"})
        self.assertEqual(items, [("comment", "src/b.py", 2, "# note")])
        self.assertEqual(checks["diff"]["added"], 3)

    def test_e2_an_attribute_does_not_hide_a_file(self):
        items, checks = self.judged({"src/.gitattributes": b"*.py -diff\n", "src/b.py": b"x = 1\n# note\n"})
        self.assertEqual(items, [("comment", "src/b.py", 2, "# note")])
        self.assertEqual((checks["diff"]["passed"], checks["diff"]["total"]), (False, 3))

    def test_e3_a_picture_adds_nothing(self):
        items, checks = self.judged({"src/pic.png": PNG})
        self.assertEqual(items, [])
        self.assertEqual(checks["scope"]["paths"], ["src/pic.png"])
        self.assertEqual(checks["diff"], {"passed": True, "max": 1, "added": 0, "removed": 0, "total": 0})

    def test_e4_lone_carriage_returns_do_not_join_lines(self):
        items, checks = self.judged({"src/b.py": LONE})
        self.assertEqual(items, [("comment", "src/b.py", 1, "# note")])
        self.assertEqual((checks["diff"]["passed"], checks["diff"]["added"]), (False, 3))

    def test_r5_e6_inspect_shows_every_patch_of_the_tar_as_delivered(self):
        delivery = self.send({"src/a.txt": b"one\rtwo\r\nthree\n"}, {"src/b.txt": b"four\n"})
        answer = self.app.inspect(self.job, diff=True)
        self.assertEqual(answer["files"], [{"file": "src/a.txt", "added": 2, "removed": 0},
                                           {"file": "src/b.txt", "added": 1, "removed": 0}])
        self.assertIn("\n+one\rtwo\n+three\n", answer["diff"])
        (Path(delivery["files"]) / "patches" / "0001-a.patch").write_bytes(b"changed\n")
        self.assertEqual(self.app.inspect(self.job, diff=True), answer)
        self.assertEqual(self.app.judge(self.job)["checks"]["scope"]["paths"], ["src/a.txt", "src/b.txt"])
        tar = make_tar(Path(delivery["tar"]), [("patches/0001-a.patch", b"changed\n")])
        for found in (sha256_file(tar), "missing"):
            with self.assertRaises(LightjobError) as caught:
                self.app.inspect(self.job, diff=True)
            self.assertEqual(str(caught.exception), f"delivery 1 of job {self.job} was altered: its tar hashes to "
                                                    f"{found}, recorded {delivery['sha256']}")
            tar.unlink(missing_ok=True)


class MovedHeadTests(ScanCase):
    gate_lines = ["max-diff: 1", "mutants: 5", "git reset --soft HEAD~1", "python -m unittest discover -s src"]

    def test_r4_e5_a_gate_that_moves_head_does_not_empty_the_diff(self):
        tests = (b"import unittest\n\nimport limits\n\n\nclass LimitTests(unittest.TestCase):\n"
                 b"    def test_limit(self):\n        self.assertGreater(limits.LIMIT, 0)\n")
        items, checks = self.judged({"src/limits.py": b"LIMIT = 3\n# note\n", "src/test_limits.py": tests})
        self.assertEqual([item[:3] for item in items], [("comment", "src/limits.py", 2), ("mutant", "src/limits.py", 1)])
        self.assertEqual((checks["diff"]["passed"], checks["diff"]["added"]), (False, 10))
        self.assertEqual((checks["mutants"]["made"], checks["mutants"]["survived"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
