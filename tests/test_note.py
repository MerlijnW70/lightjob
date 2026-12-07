import json
import re
import subprocess
import sys
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from lightjob.jobs import NOTES_RULE, now
from lightjob.server import TOOL_NAMES, dumps, tool_result
from lightjob.store import LightjobError
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import GATE_ANSWER, load_tests
from test_resume import NOTES, ResumeCase, snapshot

NAME = re.compile(r"^\d{8}T\d{12}-[0-9a-f]{8}\.json$")
LIMIT = 17000
CHILD = (
    "import sys, time\n"
    "from pathlib import Path\n"
    "from lightjob.jobs import Lightjob\n"
    "app = Lightjob(sys.argv[1])\n"
    "Path(sys.argv[4]).touch()\n"
    "while not Path(sys.argv[3]).exists():\n"
    "    time.sleep(0.005)\n"
    "for n in range(20):\n"
    "    app.note(sys.argv[2], sys.argv[5] + str(n))\n"
)


class NoteCase(ResumeCase):
    def folder(self):
        return self.base / "state" / "jobs" / self.job / "notes"

    def files(self):
        return sorted(p.name for p in self.folder().iterdir())

    def stored(self):
        return self.app.store.load_job(self.job)

    def listed(self):
        return self.app.resume(self.job)

    def call(self, **arguments):
        result = tool_result(self.app, {"name": "job_note", "arguments": arguments})
        return result["isError"], result["content"][0]["text"]


class WriteTests(NoteCase):
    def test_a_note_is_stored_stripped_and_returned(self):
        before = datetime.now(timezone.utc)
        record = self.app.note(self.job, "  keep the head  ")
        after = datetime.now(timezone.utc)
        self.assertEqual(sorted(record), ["id", "stamp", "text", "written"])
        self.assertEqual(record["text"], "keep the head")
        self.assertEqual(record["stamp"], {"state": "open", "rounds": 0, "spec_version": 1})
        self.assertEqual(record["written"][-6:], "+00:00")
        written = datetime.fromisoformat(record["written"])
        self.assertTrue(before.replace(microsecond=0) <= written <= after)
        self.assertEqual(self.files(), [record["id"] + ".json"])
        self.assertRegex(self.files()[0], NAME)
        path = self.folder() / self.files()[0]
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), record)
        self.assertEqual(self.app.notes(self.stored()), [record])

    def test_the_name_starts_with_the_utc_time(self):
        before = datetime.now(timezone.utc)
        record = self.app.note(self.job, "when")
        after = datetime.now(timezone.utc)
        stamp = datetime.strptime(record["id"][:21], "%Y%m%dT%H%M%S%f").replace(tzinfo=timezone.utc)
        self.assertTrue(before <= stamp <= after)
        self.assertEqual(record["id"][21], "-")
        self.assertEqual(len(record["id"]), 30)

    def test_a_note_is_taken_in_every_state(self):
        self.app.note(self.job, "open")
        self.deliver()
        self.assertEqual(self.app.note(self.job, "delivered")["stamp"]["state"], "delivered")
        report = self.app.judge(self.job)
        self.assertEqual(self.app.note(self.job, "judged")["stamp"]["state"], "judged")
        self.app.verdict(self.job, True, "", self.accept_all(report))
        self.assertEqual(self.app.note(self.job, "passed")["stamp"]["state"], "passed")
        self.app.pay(self.job)
        paid = self.app.note(self.job, "paid")
        self.assertEqual(paid["stamp"], {"state": "paid", "rounds": 1, "spec_version": 1})
        self.assertEqual(len(self.app.notes(self.stored())), 5)

    def test_a_note_on_a_closed_job(self):
        self.app.close(self.job, "gone")
        record = self.app.note(self.job, "after")
        self.assertEqual(record["stamp"]["state"], "closed")
        self.assertEqual(self.listed()["notes"][0]["text"], "after")

    def test_a_note_on_an_open_job_never_writes_job_json(self):
        path = self.base / "state" / "jobs" / self.job / "job.json"
        before = path.read_bytes()
        self.app.note(self.job, "one")
        self.app.note(self.job, "two")
        self.assertEqual(path.read_bytes(), before)

    def test_the_text_is_refused_unless_it_is_one_to_a_thousand_characters(self):
        for bad in (None, "", "  \n\t ", 7, ["a"], {"a": 1}):
            with self.subTest(text=bad):
                with self.assertRaisesRegex(LightjobError, "^text must be a non-empty string$"):
                    self.app.note(self.job, bad)
        with self.assertRaisesRegex(LightjobError, "^text must be at most 1000 characters$"):
            self.app.note(self.job, "x" * 1001)
        with self.assertRaisesRegex(LightjobError, "^text must be at most 1000 characters$"):
            self.app.note(self.job, " " + "x" * 1001 + " ")
        self.assertFalse(self.folder().exists())
        self.assertEqual(len(self.app.note(self.job, "x" * 1000)["text"]), 1000)
        self.assertEqual(len(self.app.note(self.job, " " + "y" * 1000 + " ")["text"]), 1000)
        self.assertEqual(len(self.files()), 2)

    def test_an_unknown_or_invalid_job_is_refused(self):
        for bad in ("99", "0", "abc", 7):
            with self.subTest(job=bad):
                with self.assertRaises(LightjobError) as status:
                    self.app.status(bad)
                with self.assertRaises(LightjobError) as note:
                    self.app.note(bad, "text")
                self.assertEqual(str(note.exception), str(status.exception))
        self.assertFalse(self.folder().exists())

    def test_two_notes_in_one_microsecond_both_stay(self):
        real = datetime
        fixed = real(2026, 1, 2, 3, 4, 5, 678901, tzinfo=timezone.utc)

        class Frozen(real):
            @classmethod
            def now(cls, tz=None):
                return fixed

        import lightjob.jobs as jobs
        jobs.datetime = Frozen
        try:
            a = self.app.note(self.job, "a")
            b = self.app.note(self.job, "b")
        finally:
            jobs.datetime = real
        self.assertTrue(a["id"].startswith("20260102T030405678901-"))
        self.assertTrue(b["id"].startswith("20260102T030405678901-"))
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual(sorted(n["text"] for n in self.app.notes(self.stored())), ["a", "b"])

    def test_the_tool_answers_with_the_stored_note(self):
        error, text = self.call(job=self.job, text=" via tool ")
        self.assertFalse(error)
        answer = json.loads(text)
        self.assertEqual(answer["text"], "via tool")
        self.assertEqual(self.app.notes(self.stored()), [answer])
        error, text = self.call(job=self.job)
        self.assertTrue(error)
        self.assertEqual(text, "job_note needs the argument(s) text")
        error, _ = self.call(job=self.job, text="x", more=1)
        self.assertTrue(error)

    def test_the_schema_requires_job_and_text(self):
        schema = TOOL_NAMES["job_note"]["inputSchema"]
        self.assertEqual(sorted(schema["properties"]), ["job", "text"])
        self.assertEqual(schema["required"], ["job", "text"])
        self.assertFalse(schema["additionalProperties"])


class ReadTests(NoteCase):
    def test_a_job_without_notes_lists_none(self):
        answer = self.listed()
        self.assertEqual(answer["notes"], [])
        self.assertNotIn("more_notes", answer)
        self.assertEqual(answer["notes_rule"], NOTES_RULE)
        self.assertEqual(NOTES_RULE, "Notes are context only; the spec and its versions decide. "
                                     "Change a requirement with job_answer and a new spec version.")
        self.assertEqual(self.app.status(self.job)["notes"], [])
        self.assertEqual(self.app.resume()["jobs"][0]["notes"], 0)

    def test_notes_come_newest_first_with_their_fields(self):
        first = self.app.note(self.job, "first")
        second = self.app.note(self.job, "second")
        shown = self.listed()["notes"]
        self.assertEqual(shown, [
            {"written": second["written"], "text": "second", "stamp": second["stamp"], "stale": False},
            {"written": first["written"], "text": "first", "stamp": first["stamp"], "stale": False}])
        self.assertEqual([n["text"] for n in self.app.status(self.job)["notes"]], ["first", "second"])
        self.assertEqual(self.app.resume()["jobs"][0]["notes"], 2)

    def test_five_notes_fill_the_window_and_six_add_more_notes(self):
        for n in range(5):
            self.app.note(self.job, f"n{n}")
        answer = self.listed()
        self.assertEqual([n["text"] for n in answer["notes"]], ["n4", "n3", "n2", "n1", "n0"])
        self.assertNotIn("more_notes", answer)
        self.app.note(self.job, "n5")
        answer = self.listed()
        self.assertEqual([n["text"] for n in answer["notes"]], ["n5", "n4", "n3", "n2", "n1"])
        self.assertEqual(answer["more_notes"], 1)
        for n in range(6, 12):
            self.app.note(self.job, f"n{n}")
        answer = self.listed()
        self.assertEqual(answer["more_notes"], 7)
        self.assertEqual(len(answer["notes"]), 5)
        self.assertEqual(len(self.app.status(self.job)["notes"]), 12)
        self.assertEqual(self.app.resume()["jobs"][0]["notes"], 12)

    def test_stale_is_false_right_after_writing(self):
        self.app.note(self.job, "fresh")
        self.assertFalse(self.listed()["notes"][0]["stale"])

    def test_a_delivery_makes_a_note_stale(self):
        self.app.note(self.job, "before")
        self.deliver()
        shown = self.listed()["notes"]
        self.assertTrue(shown[0]["stale"])
        self.app.note(self.job, "after")
        self.assertEqual([n["stale"] for n in self.listed()["notes"]], [False, True])

    def test_a_changed_state_makes_a_note_stale(self):
        self.deliver()
        report = self.app.judge(self.job)
        self.app.note(self.job, "judged")
        self.assertFalse(self.listed()["notes"][0]["stale"])
        self.app.verdict(self.job, True, "", self.accept_all(report))
        self.assertEqual(self.listed()["state"], "passed")
        self.assertTrue(self.listed()["notes"][0]["stale"])

    def test_a_failed_verdict_makes_a_note_stale(self):
        self.deliver()
        self.app.judge(self.job)
        self.app.note(self.job, "judged")
        self.app.verdict(self.job, False, "no", [])
        self.assertTrue(self.listed()["notes"][0]["stale"])

    def test_a_new_spec_version_makes_a_note_stale(self):
        self.app.note(self.job, "v1")
        self.app.question(self.job, "which?")
        self.app.answer(self.job, "q1", "this one")
        self.assertFalse(self.listed()["notes"][0]["stale"])
        spec = (self.repo / "docs" / "spec.md").read_text(encoding="utf-8")
        (self.repo / "docs" / "spec.md").write_text(spec + "\nMore.\n", encoding="utf-8")
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-am", "v2"],
                       cwd=self.repo, check=True)
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, check=True, capture_output=True,
                              text=True).stdout.strip()
        self.app.question(self.job, "again?")
        self.app.answer(self.job, "q2", "pinned", "docs/spec.md", head)
        shown = self.listed()
        self.assertEqual(shown["spec"]["version"], 2)
        self.assertEqual(shown["notes"][0]["stamp"]["spec_version"], 1)
        self.assertTrue(shown["notes"][0]["stale"])

    def test_a_foreign_name_and_invalid_json_are_skipped(self):
        keep = self.app.note(self.job, "keep")
        folder = self.folder()
        (folder / "readme.json").write_text(json.dumps({"text": "foreign"}), encoding="utf-8")
        (folder / "20260101T000000000000-ABCDEF01.json").write_text("{}", encoding="utf-8")
        (folder / "20260101T000000000000-abcdef01.txt").write_text("{}", encoding="utf-8")
        (folder / "x20260101T000000000000-abcdef01.json").write_text("{}", encoding="utf-8")
        (folder / "20260101T000000000000-abcdef012.json").write_text("{}", encoding="utf-8")
        (folder / "20260101T000000000000-abcdef01.json").write_text("{half", encoding="utf-8")
        (folder / "20260101T000000000001-abcdef01.json").write_bytes(b"\xff\xfe\x00")
        (folder / "20260101T000000000002-abcdef01.json").write_text("[1]", encoding="utf-8")
        notes = self.app.notes(self.stored())
        self.assertEqual(notes, [keep])
        self.assertEqual(self.listed()["notes"][0]["text"], "keep")
        self.assertEqual(self.app.resume()["jobs"][0]["notes"], 1)

    def test_notes_are_ordered_by_name(self):
        folder = self.folder()
        folder.mkdir(parents=True)
        for name, text in (("20260101T000000000002-00000001", "c"), ("20260101T000000000000-00000009", "a"),
                           ("20260101T000000000001-00000005", "b")):
            record = {"id": name, "text": text, "written": now(), "stamp": {"state": "open", "rounds": 0,
                                                                              "spec_version": 1}}
            (folder / f"{name}.json").write_text(json.dumps(record), encoding="utf-8")
        self.assertEqual([n["text"] for n in self.app.notes(self.stored())], ["a", "b", "c"])
        self.assertEqual([n["text"] for n in self.listed()["notes"]], ["c", "b", "a"])

    def test_resume_with_notes_changes_no_file(self):
        self.app.note(self.job, "one")
        root = self.base / "state"
        before = snapshot(root)
        self.listed()
        self.app.resume()
        self.app.status(self.job)
        self.assertEqual(snapshot(root), before)


class ProcessTests(NoteCase):
    def test_two_processes_write_forty_readable_notes(self):
        state = str(self.base / "state")
        start = self.base / "go"
        ready = [self.base / "ready1", self.base / "ready2"]
        root = str(Path(__file__).resolve().parent.parent)
        children = [subprocess.Popen([sys.executable, "-c", CHILD, state, self.job, str(start), str(r), tag],
                                     cwd=root, stderr=subprocess.PIPE, text=True)
                    for r, tag in zip(ready, ("a", "b"))]
        try:
            deadline = time.monotonic() + 60
            while not all(r.exists() for r in ready):
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            start.touch()
            for child in children:
                _, err = child.communicate(timeout=120)
                self.assertEqual(child.returncode, 0, err)
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                    child.wait()
        notes = self.app.notes(self.stored())
        self.assertEqual(len(notes), 40)
        self.assertEqual(sorted(n["text"] for n in notes),
                         sorted(f"{tag}{n}" for tag in "ab" for n in range(20)))
        self.assertEqual(len({n["id"] for n in notes}), 40)
        self.assertEqual(len(self.files()), 40)
        self.assertEqual(self.listed()["more_notes"], 35)


class BoundTests(NoteCase):
    def test_the_longest_answer_with_twenty_long_notes_fits(self):
        for _ in range(9):
            self.deliver()
            self.app.verdict(self.job, False, "f" * 2000, [])
        for n in range(10):
            self.app.question(self.job, "q" * 500)
        job = self.stored()
        self.app.store.save_job({**job, "title": "T" * 1000})
        self.judged_with(["- R1 R2 R3 R4 R5 R6 R7 R8 R9 R10 R11 " + "x" * 2000 for _ in range(50)])
        for n in range(20):
            self.app.note(self.job, chr(ord("a") + n) * 1000)
        answer = self.listed()
        self.assertEqual(len(answer["notes"]), 5)
        self.assertEqual([len(n["text"]) for n in answer["notes"]], [1000] * 5)
        self.assertEqual(answer["more_notes"], 15)
        self.assertEqual(len(answer["open_items"]), 20)
        text = dumps(answer)
        self.assertLessEqual(len(text), LIMIT)
        listed = tool_result(self.app, {"name": "job_resume", "arguments": {"job": self.job}})
        self.assertEqual(listed["content"][0]["text"], text)


if __name__ == "__main__":
    unittest.main()
