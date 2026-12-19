import shutil
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

from lightjob.numbers import measured_numbers, number_items, read_delivered_log, read_judge_logs
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import GATE_ANSWER, JobCase, load_tests, make_spec

PRINT_GATE = "python -c \"print('ran 7.25 s')\""


class MeasuredTests(unittest.TestCase):
    def test_every_unit_is_found_with_and_without_a_space(self):
        notes = "a 1 s b 2ms c 3 % d 4KB e 5 KiB f 6 MB g 7MiB h 8 GB i 9 GiB j 10x k 11 fps l 12 tests m 13 files n 14 frames\n"
        found = [(n, u) for _, n, u, _ in measured_numbers(notes)]
        self.assertEqual(found, [("1", "s"), ("2", "ms"), ("3", "%"), ("4", "KB"), ("5", "KiB"), ("6", "MB"),
                                 ("7", "MiB"), ("8", "GB"), ("9", "GiB"), ("10", "x"), ("11", "fps"),
                                 ("12", "tests"), ("13", "files"), ("14", "frames")])

    def test_percent_and_tests_are_handled(self):
        found = measured_numbers("coverage 100 % and 404 tests\n")
        self.assertEqual([(n, u) for _, n, u, _ in found], [("100", "%"), ("404", "tests")])

    def test_words_that_only_start_with_a_unit_are_not_numbers(self):
        self.assertEqual(measured_numbers("5 seconds, 3 sx, 2 testsuite, 4 xs\n"), [])

    def test_a_number_inside_a_word_is_skipped(self):
        self.assertEqual(measured_numbers("item2 s and v1.5 s and x10 s\n"), [])

    def test_a_decimal_is_kept_whole(self):
        found = measured_numbers("took 1.35 s\n")
        self.assertEqual([(n, u) for _, n, u, _ in found], [("1.35", "s")])

    def test_the_line_number_and_text_are_given(self):
        found = measured_numbers("one\n\n  took 1.35 s here  \n")
        self.assertEqual(found, [(3, "1.35", "s", "took 1.35 s here")])

    def test_crlf_does_not_shift_lines(self):
        found = measured_numbers("a\r\nb\r\n2 s\r\n")
        self.assertEqual(found, [(3, "2", "s", "2 s")])

    def test_fenced_blocks_are_ignored(self):
        notes = "1 s\n```\n2 s\n```\n3 s\n~~~\n4 s\n~~~\n5 s\n"
        self.assertEqual([n for _, n, _, _ in measured_numbers(notes)], ["1", "3", "5"])

    def test_inline_code_spans_are_ignored(self):
        notes = "root_flare `1.35x` and `0.65x` radius, took 2.5 s\n"
        self.assertEqual([(n, u) for _, n, u, _ in measured_numbers(notes)], [("2.5", "s")])

    def test_a_longer_fence_is_not_closed_by_a_shorter_one(self):
        notes = "````\n2 s\n```\n3 s\n````\n4 s\n"
        self.assertEqual([n for _, n, _, _ in measured_numbers(notes)], ["4"])

    def test_a_fence_of_the_other_kind_does_not_close(self):
        notes = "```\n2 s\n~~~\n3 s\n```\n4 s\n"
        self.assertEqual([n for _, n, _, _ in measured_numbers(notes)], ["4"])

    def test_a_fence_line_with_text_does_not_close(self):
        notes = "```\n2 s\n``` 3 s\n4 s\n```\n5 s\n"
        self.assertEqual([n for _, n, _, _ in measured_numbers(notes)], ["5"])

    def test_headings_are_ignored(self):
        notes = "# Took 1 s\n## 2 tests\n   ### 3 s\n#4 s\n####### 5 s\n"
        self.assertEqual([n for _, n, _, _ in measured_numbers(notes)], ["4", "5"])

    def test_requirement_and_edge_ids_are_ignored(self):
        self.assertEqual(measured_numbers("R1 s, E12 x, R3 files\n"), [])

    def test_commit_ids_are_ignored(self):
        notes = "built on 8a0e628c624705da3ea581678b21a2f61a0be1cc s and 8a0e628 x\n"
        self.assertEqual(measured_numbers(notes), [])

    def test_a_plain_long_number_is_still_found(self):
        found = measured_numbers("1234567 files and 123456789012345678901234567890123456789 s\n")
        self.assertEqual([(n, u) for _, n, u, _ in found], [("1234567", "files"), ("123456789012345678901234567890123456789", "s")])

    def test_a_short_hex_word_is_not_a_commit(self):
        found = measured_numbers("abcdef 5 s\n")
        self.assertEqual([(n, u) for _, n, u, _ in found], [("5", "s")])

    def test_repeats_on_one_line_count_once(self):
        found = measured_numbers("2 s then 2 s and 2 tests and 3 s\n2 s\n")
        self.assertEqual([(i, n, u) for i, n, u, _ in found], [(1, "2", "s"), (1, "2", "tests"), (1, "3", "s"), (2, "2", "s")])


class ItemTests(unittest.TestCase):
    def test_a_backed_number_gives_no_item(self):
        self.assertEqual(number_items("took 13.7 s\n", "ran 13.7 s total"), [])

    def test_the_same_text_is_needed(self):
        items = number_items("took 13.7 s\n", "ran 13.70 s total")
        self.assertEqual(len(items), 1)

    def test_a_prefix_of_a_longer_number_does_not_back(self):
        self.assertEqual(len(number_items("took 13 s\n", "ran 130 s and 1.13 s")), 1)

    def test_any_log_can_back(self):
        self.assertEqual(number_items("2 s and 3 s\n", "2", "3"), [])

    def test_item_fields(self):
        items = number_items("a\ntook 1.35 s\n", "nothing")
        self.assertEqual(items, [{"kind": "number", "file": "notes.md", "line": 2, "text": "1.35 s: took 1.35 s"}])


class LogReadTests(unittest.TestCase):
    def test_delivered_log_and_judge_logs_are_read(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            (base / "gate.log").write_bytes(b"one\n")
            (base / "other.log").write_bytes(b"two\n")
            (base / "notes.md").write_text("9 s\n", encoding="utf-8")
            with tarfile.open(base / "d.tar", "w") as tar:
                tar.add(base / "other.log", "sub/run.log")
                tar.add(base / "gate.log", "gate.log")
                tar.add(base / "notes.md", "notes.md")
            self.assertEqual(read_delivered_log(base / "d.tar"), "one\ntwo\n")
            with tarfile.open(base / "e.tar", "w") as tar:
                tar.add(base / "notes.md", "notes.md")
            self.assertEqual(read_delivered_log(base / "e.tar"), "")
            logs = base / "logs"
            logs.mkdir()
            (logs / "gate-1.log").write_text("g1", encoding="utf-8")
            (logs / "gate-2.log").write_text("g2", encoding="utf-8")
            (logs / "repeat-1.log").write_text("r1", encoding="utf-8")
            (logs / "mutant.log").write_text("m", encoding="utf-8")
            self.assertEqual(read_judge_logs(logs), "g1\ng2\nr1")


class NumberJudgeTests(JobCase):
    gate_lines = [GATE_ANSWER, PRINT_GATE]

    def delivered(self, notes, log):
        source = self.delivery(self.good_files(), notes=notes)
        target = self.base / f"delivery-{self.rounds}"
        shutil.copytree(source, target)
        (target / "gate.log").write_text(log, encoding="utf-8")
        self.app.deliver(self.job, str(target))
        return self.app.judge(self.job)

    def numbers(self, report):
        return [i for i in report["open_items"] if i["kind"] == "number"]

    def test_a_number_in_the_delivered_log_is_backed(self):
        report = self.delivered("# Notes\n\nTook 41.5 s.\n", "took 41.5 s\n")
        self.assertEqual(self.numbers(report), [])

    def test_a_number_only_in_the_judge_log_is_backed(self):
        report = self.delivered("# Notes\n\nTook 7.25 s.\n", "nothing here\n")
        self.assertEqual(self.numbers(report), [])

    def test_an_unbacked_number_is_an_item_between_deviations_and_evidence(self):
        notes = "# Notes\n\nTook 1.35 s.\n\n## Deviations\n\nR1: early\n"
        report = self.delivered(notes, "log\n")
        self.assertEqual([(i["kind"], i["id"]) for i in report["open_items"]],
                         [("deviation", "item-1"), ("number", "item-2")])
        item = report["open_items"][1]
        self.assertEqual((item["file"], item["line"], item["text"]), ("notes.md", 3, "1.35 s: Took 1.35 s."))
        self.assertTrue(report["passed"])

    def test_answered_number_items_can_pass(self):
        report = self.delivered("# Notes\n\n100 % and 404 tests.\n", "log\n")
        self.assertEqual([i["text"].split(":")[0] for i in self.numbers(report)], ["100 %", "404 tests"])
        answers = [{"id": i["id"], "accept": True, "why": "measured earlier"} for i in report["open_items"]]
        self.assertTrue(self.app.verdict(self.job, True, "", answers)["verdict"]["pass"])

    def test_numbers_in_fences_and_headings_give_no_item(self):
        notes = "# Took 9 s\n\n```\n8 s\n```\n"
        self.assertEqual(self.delivered(notes, "log\n")["open_items"], [])

    def test_a_delivery_without_numbers_keeps_its_items(self):
        notes = "# Notes\n\n## Deviations\n\nR1: early\n"
        report = self.delivered(notes, "log\n")
        self.assertEqual([(i["id"], i["kind"]) for i in report["open_items"]], [("item-1", "deviation")])

    def test_clone_gate_timings_back_notes_numbers(self):
        worker = self.base / "worker"
        from test_lightjob import git
        git(["clone", "--quiet", str(self.repo), str(worker)], self.base)
        (worker / "src" / "app.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
        git(["add", "-A"], worker)
        git(["commit", "--quiet", "-m", "work"], worker)
        gate_out = self.app.gate(self.job, str(worker), full=True)
        secs = gate_out["commands"][0][1]
        notes = f"# Notes\n\nGate took {secs} s.\n\n## Deviations\n\nnone\n"
        self.app.deliver(self.job, clone=str(worker), notes=notes)
        report = self.app.judge(self.job)
        self.assertEqual(self.numbers(report), [])

        bad_notes = f"# Notes\n\nGate took {secs} s and fake 99.99 s.\n\n## Deviations\n\nnone\n"
        self.app.deliver(self.job, clone=str(worker), notes=bad_notes)
        report2 = self.app.judge(self.job)
        self.assertEqual([i["text"].split(":")[0] for i in self.numbers(report2)], ["99.99 s"])


if __name__ == "__main__":
    unittest.main()
