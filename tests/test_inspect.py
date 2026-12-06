import json
import sys
from pathlib import Path

from lightjob.inspecting import DIFF_LIMIT
from lightjob.server import tool_result
from lightjob.store import LightjobError
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import JobCase, load_tests

LONG = "# " + "x" * 150
DEVIATION = "R1: returns 42 early because the answer was needed sooner, " + "and so on " * 20 + "end."
NOTES = f"# Notes\n\n## Deviations\n\n{DEVIATION}\n  continued here\nR2: second one.\n"
BIG = "".join(f"line number {n} of the big file\n" for n in range(4000))


def inspect(case, **arguments):
    result = tool_result(case.app, {"name": "job_inspect", "arguments": {"job": case.job, **arguments}})
    text = result["content"][0]["text"]
    return result["isError"], (text if result["isError"] else json.loads(text))


def patch_text(case, n=1):
    folder = Path(case.app.store.load_job(case.job)["deliveries"][n - 1]["files"]) / "patches"
    return "".join(p.read_text(encoding="utf-8") for p in sorted(folder.glob("*.patch")))


class ItemTests(JobCase):
    def judged(self, notes=NOTES):
        files = {"src/app.py": "def answer():\n    " + LONG + "\n    return 42\n"}
        self.app.deliver(self.job, self.delivery(files, notes=notes))
        self.app.judge(self.job)

    def test_comment_item_is_returned_whole(self):
        self.judged()
        error, answer = inspect(self, item="item-1")
        self.assertFalse(error, answer)
        self.assertEqual(answer, {"job": self.job, "delivery": 1, "id": "item-1", "kind": "comment",
                                  "file": "src/app.py", "line": 2, "text": LONG})

    def test_long_deviation_is_returned_whole_with_its_notes_line(self):
        self.judged()
        error, answer = inspect(self, item="item-2")
        self.assertFalse(error, answer)
        whole = DEVIATION + " continued here"
        self.assertGreater(len(whole), 120)
        self.assertEqual(answer["kind"], "deviation")
        self.assertEqual(answer["file"], "notes.md")
        self.assertEqual(answer["line"], None)
        self.assertEqual(answer["text"], whole)
        self.assertEqual(answer["deviation"], whole)

    def test_second_deviation_is_its_own_line(self):
        self.judged()
        error, answer = inspect(self, item="item-3")
        self.assertFalse(error, answer)
        self.assertEqual(answer["deviation"], "R2: second one.")

    def test_deviation_is_read_from_the_notes_as_delivered(self):
        self.judged()
        job = self.app.store.load_job(self.job)
        notes = Path(job["deliveries"][0]["files"]) / "notes.md"
        notes.write_text("## Deviations\n\nR1: " + "changed " * 30 + "\n\nR2: other\n", encoding="utf-8")
        error, answer = inspect(self, item="item-2")
        self.assertFalse(error, answer)
        self.assertEqual(answer["deviation"], ("R1: " + "changed " * 30).strip())
        self.assertEqual(answer["text"], DEVIATION + " continued here")

    def test_deviation_falls_back_to_the_item_text_without_notes(self):
        self.judged()
        job = self.app.store.load_job(self.job)
        (Path(job["deliveries"][0]["files"]) / "notes.md").unlink()
        error, answer = inspect(self, item="item-2")
        self.assertFalse(error, answer)
        self.assertEqual(answer["deviation"], answer["text"])

    def test_latest_report_is_read(self):
        self.judged()
        self.app.verdict(self.job, False, "no", [{"id": "item-1", "accept": False, "why": "w"},
                                                 {"id": "item-2", "accept": False, "why": "w"},
                                                 {"id": "item-3", "accept": False, "why": "w"}])
        self.app.deliver(self.job, self.delivery({"src/app.py": "def answer():\n    return 42\n"}, notes="# N\n"))
        self.app.judge(self.job)
        error, text = inspect(self, item="item-1")
        self.assertTrue(error)
        self.assertIn("its items are none", text)
        self.assertIn("job " + self.job, text)

    def test_item_the_report_does_not_have(self):
        self.judged()
        error, text = inspect(self, item="item-9")
        self.assertTrue(error)
        self.assertEqual(text, f"job {self.job} has no item 'item-9' in its latest report; "
                               "its items are item-1, item-2, item-3")

    def test_item_without_a_report(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        error, text = inspect(self, item="item-1")
        self.assertTrue(error)
        self.assertEqual(text, f"job {self.job} has no report yet; the poster judges a delivery with job_judge")

    def test_item_of_a_job_without_delivery(self):
        error, text = inspect(self, item="item-1")
        self.assertTrue(error)
        self.assertIn("has no report yet", text)

    def test_item_and_diff_together_or_neither(self):
        self.judged()
        error, text = inspect(self, item="item-1", diff=True)
        self.assertTrue(error)
        self.assertEqual(text, "give item or diff, not both")
        error, text = inspect(self)
        self.assertTrue(error)
        self.assertEqual(text, "give item (an open item id such as item-2) or diff=true")
        error, text = inspect(self, diff=False)
        self.assertTrue(error)
        self.assertEqual(text, "give item (an open item id such as item-2) or diff=true")

    def test_file_goes_with_diff_only(self):
        self.judged()
        error, text = inspect(self, item="item-1", file="src/app.py")
        self.assertTrue(error)
        self.assertEqual(text, "file goes with diff=true only")

    def test_item_must_be_text(self):
        self.judged()
        error, text = inspect(self, item=7)
        self.assertTrue(error)
        self.assertIn("item", text)


class DiffTests(JobCase):
    def test_diff_is_the_patches_and_counts_lines(self):
        files = {"src/app.py": "def answer():\n    return 42\n", "docs/a.txt": "one\ntwo\n"}
        self.app.deliver(self.job, self.delivery(files))
        error, answer = inspect(self, diff=True)
        self.assertFalse(error, answer)
        self.assertEqual(answer["diff"], patch_text(self))
        self.assertEqual(answer["job"], self.job)
        self.assertEqual(answer["delivery"], 1)
        self.assertNotIn("truncated", answer)
        self.assertNotIn("bytes", answer)
        self.assertEqual(answer["files"], [{"file": "docs/a.txt", "added": 2, "removed": 0},
                                           {"file": "src/app.py", "added": 1, "removed": 1}])

    def test_removed_lines_are_counted(self):
        self.app.deliver(self.job, self.delivery({"src/app.py": "def answer():\n    return 42\n"}))
        self.app.deliver(self.job, self.delivery({"src/app.py": "def answer():\n    return 43\n"},
                                                 extra_commit={"src/app.py": "def answer():\n    return 44\n"}))
        error, answer = inspect(self, diff=True)
        self.assertFalse(error, answer)
        self.assertEqual(answer["delivery"], 2)
        self.assertEqual(answer["files"], [{"file": "src/app.py", "added": 1, "removed": 1}])

    def test_dashes_in_the_text_are_counted(self):
        text = "-- a\n++ b\n--- c\n+++ d\n"
        self.app.deliver(self.job, self.delivery({"src/app.py": text}))
        error, answer = inspect(self, diff=True)
        self.assertFalse(error, answer)
        self.assertEqual(answer["files"], [{"file": "src/app.py", "added": 4, "removed": 2}])

    def test_file_limits_the_diff(self):
        files = {"src/app.py": "def answer():\n    return 42\n", "docs/a.txt": "one\ntwo\n"}
        self.app.deliver(self.job, self.delivery(files))
        error, answer = inspect(self, diff=True, file="docs/a.txt")
        self.assertFalse(error, answer)
        self.assertIn("diff --git a/docs/a.txt b/docs/a.txt", answer["diff"])
        self.assertIn("+two", answer["diff"])
        self.assertNotIn("src/app.py", answer["diff"])
        self.assertNotIn("Subject", answer["diff"])
        self.assertTrue(answer["diff"].startswith("diff --git "))
        self.assertEqual([f["file"] for f in answer["files"]], ["docs/a.txt", "src/app.py"])

    def test_signature_is_not_part_of_a_limited_diff(self):
        self.app.deliver(self.job, self.delivery({"docs/a.txt": "one\n"}))
        error, answer = inspect(self, diff=True, file="docs/a.txt")
        self.assertFalse(error, answer)
        self.assertTrue(answer["diff"].endswith("+one\n"))

    def test_file_the_delivery_does_not_change(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        error, text = inspect(self, diff=True, file="README.md")
        self.assertTrue(error)
        self.assertEqual(text, f"delivery 1 of job {self.job} does not change 'README.md'; it changes src/app.py")

    def test_diff_without_a_delivery(self):
        error, text = inspect(self, diff=True)
        self.assertTrue(error)
        self.assertEqual(text, f"job {self.job} has no delivery yet; a worker delivers with job_deliver")

    def test_diff_needs_no_report(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        error, answer = inspect(self, diff=True)
        self.assertFalse(error, answer)

    def test_big_diff_is_cut_at_a_line_boundary(self):
        self.app.deliver(self.job, self.delivery({"docs/big.txt": BIG}))
        full = patch_text(self)
        error, answer = inspect(self, diff=True)
        self.assertFalse(error, answer)
        size = len(full.encode("utf-8"))
        self.assertGreater(size, DIFF_LIMIT)
        self.assertIs(answer["truncated"], True)
        self.assertEqual(answer["bytes"], size)
        self.assertTrue(full.startswith(answer["diff"]))
        self.assertTrue(answer["diff"].endswith("\n"))
        self.assertLessEqual(len(answer["diff"].encode("utf-8")), DIFF_LIMIT)
        rest = full[len(answer["diff"]):]
        self.assertGreater(len(answer["diff"].encode("utf-8")) + len(rest.split("\n", 1)[0].encode("utf-8")) + 1,
                           DIFF_LIMIT)
        self.assertEqual(answer["files"], [{"file": "docs/big.txt", "added": 4000, "removed": 0}])

    def test_diff_under_the_limit_is_not_cut(self):
        small = "".join(f"line number {n} of the big file\n" for n in range(1500))
        self.app.deliver(self.job, self.delivery({"docs/big.txt": small}))
        full = patch_text(self)
        self.assertLess(len(full.encode("utf-8")), DIFF_LIMIT)
        self.assertGreater(len(full.encode("utf-8")), DIFF_LIMIT // 2)
        error, answer = inspect(self, diff=True)
        self.assertFalse(error, answer)
        self.assertEqual(answer["diff"], full)
        self.assertNotIn("truncated", answer)

    def test_limited_big_diff_is_cut_and_sized(self):
        self.app.deliver(self.job, self.delivery({"docs/big.txt": BIG, "docs/small.txt": "a\n"}))
        error, answer = inspect(self, diff=True, file="docs/big.txt")
        self.assertFalse(error, answer)
        self.assertIs(answer["truncated"], True)
        self.assertGreater(answer["bytes"], DIFF_LIMIT)
        self.assertLess(answer["bytes"], len(patch_text(self).encode("utf-8")))
        error, answer = inspect(self, diff=True, file="docs/small.txt")
        self.assertNotIn("truncated", answer)

    def test_unknown_job(self):
        result = tool_result(self.app, {"name": "job_inspect", "arguments": {"job": "99", "diff": True}})
        self.assertTrue(result["isError"])
        self.assertIn("does not exist", result["content"][0]["text"])

    def test_cut_is_by_bytes(self):
        text = "é" * 40000
        self.app.deliver(self.job, self.delivery({"docs/u.txt": text + "\n"}))
        error, answer = inspect(self, diff=True)
        self.assertFalse(error, answer)
        self.assertLessEqual(len(answer["diff"].encode("utf-8")), DIFF_LIMIT)
        self.assertEqual(answer["bytes"], len(patch_text(self).encode("utf-8")))


class ToolListTests(JobCase):
    def test_tool_is_listed_with_its_schema(self):
        from lightjob.server import TOOLS
        tool = next(t for t in TOOLS if t["name"] == "job_inspect")
        self.assertEqual(sorted(tool["inputSchema"]["properties"]), ["diff", "file", "item", "job"])
        self.assertEqual(tool["inputSchema"]["required"], ["job"])
