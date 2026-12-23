import json
import os
import sys
import time
import unittest
from pathlib import Path

from lightjob.jobs import Lightjob
from lightjob.server import TOOL_NAMES, dumps, tool_result
from lightjob.store import LightjobError, write_atomic
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge
from test_lightjob import GATE_ANSWER, JobCase, load_tests

KEYS = ["clone", "closed_reason", "judging", "job", "last_fail_reason", "next", "open_items", "open_questions", "repo",
        "notes", "notes_rule", "rounds", "spec", "state", "state_dir", "title"]
NOTES = "# Notes\n\n## Deviations\n\n{}\n"
BOUND = 10000


def write_status(case, value, n=1):
    path = case.app.status_path(case.job, n)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, json.dumps(value).encode("utf-8"))


def snapshot(root):
    return {p.relative_to(root).as_posix(): (p.read_bytes() if p.is_file() else None) for p in sorted(root.rglob("*"))}


class ResumeCase(JobCase):
    gate_lines = [GATE_ANSWER, "mutants: off"]

    def deliver(self, notes=None, files=None):
        files = self.good_files() if files is None else files
        if notes is None:
            return self.app.deliver(self.job, self.delivery(files))
        return self.app.deliver(self.job, self.delivery(files, notes=notes))

    def deviations(self, lines):
        return NOTES.format("\n".join(lines))

    def accept_all(self, report):
        return [{"id": i["id"], "accept": True, "why": "fine"} for i in report["open_items"]]

    def resumed(self):
        return self.app.resume(self.job)

    def next_of(self):
        return self.resumed()["next"]

    def judged_with(self, lines):
        self.deliver(notes=self.deviations(lines))
        return self.app.judge(self.job)


class StateTests(ResumeCase):
    def test_an_open_job_asks_the_worker_to_read_the_brief(self):
        answer = self.resumed()
        self.assertEqual(sorted(answer), sorted(KEYS))
        self.assertEqual(answer["job"], self.job)
        self.assertEqual(answer["title"], "answer")
        self.assertEqual(answer["state"], "open")
        self.assertEqual(answer["repo"], str(self.repo.resolve()))
        self.assertEqual(answer["spec"], {"rel": "docs/spec.md", "version": 1, "commit": self.commit})
        self.assertEqual(answer["state_dir"], str((self.base / "state").resolve()))
        self.assertEqual(answer["rounds"], 0)
        self.assertEqual(answer["open_questions"], [])
        self.assertEqual(answer["open_items"], [])
        self.assertIsNone(answer["last_fail_reason"])
        self.assertIsNone(answer["closed_reason"])
        self.assertIsNone(answer["judging"])
        self.assertEqual(answer["next"], {"tool": "job_brief", "who": "worker",
                                          "why": "read the brief, work in a clone, run job_gate, then job_deliver"})
        self.assertNotIn("more_items", answer)

    def test_a_delivery_waits_for_the_judge(self):
        self.deliver()
        answer = self.resumed()
        self.assertEqual(answer["state"], "delivered")
        self.assertEqual(answer["rounds"], 1)
        self.assertEqual(answer["next"], {"tool": "job_judge", "who": "poster",
                                          "why": "delivery 1 has no report yet; judge it"})

    def test_a_judged_delivery_names_its_open_items(self):
        report = self.judged_with(["- no retry", "- R1: no colour"])
        answer = self.resumed()
        self.assertEqual(answer["state"], "judged")
        self.assertEqual(answer["next"], {
            "tool": "job_verdict", "who": "poster",
            "why": "delivery 1 is judged; 2 open items need an answer, then record the verdict"})
        self.assertEqual(answer["open_items"], [
            {"id": i["id"], "kind": "deviation", "refs": i["refs"], "text": i["text"]}
            for i in report["open_items"]])
        self.assertEqual([i["refs"] for i in answer["open_items"]], [[], ["R1"]])
        self.assertEqual([i["text"] for i in answer["open_items"]], ["- no retry", "- R1: no colour"])

    def test_a_judged_delivery_without_items_counts_zero(self):
        self.judged_with(["None."])
        self.assertEqual(self.resumed()["open_items"], [])
        self.assertIn("0 open items", self.next_of()["why"])

    def test_non_deviation_items_have_empty_refs(self):
        files = {"src/app.py": "def answer():\n    # TODO tidy\n    return 42\n"}
        self.deliver(files=files)
        report = self.app.judge(self.job)
        comments = [i for i in report["open_items"] if i["kind"] != "deviation"]
        self.assertTrue(comments)
        listed = {i["id"]: i for i in self.resumed()["open_items"]}
        for item in comments:
            self.assertEqual(listed[item["id"]]["refs"], [])
            self.assertEqual(listed[item["id"]]["kind"], item["kind"])

    def test_a_failed_verdict_sends_the_worker_to_the_next_round(self):
        self.judged_with(["None."])
        self.app.verdict(self.job, False, "the answer is wrong", [])
        answer = self.resumed()
        self.assertEqual(answer["state"], "failed")
        self.assertEqual(answer["last_fail_reason"], "the answer is wrong")
        self.assertEqual(answer["open_items"], [])
        self.assertEqual(answer["next"], {"tool": "job_deliver", "who": "worker",
                                          "why": "round 2 answers the last fail reason"})
        self.deliver()
        self.assertEqual(self.resumed()["last_fail_reason"], "the answer is wrong")
        self.app.judge(self.job)
        self.app.verdict(self.job, False, "still wrong", [])
        self.assertEqual(self.resumed()["last_fail_reason"], "still wrong")
        self.assertEqual(self.next_of()["why"], "round 3 answers the last fail reason")

    def test_a_passed_delivery_waits_for_payment(self):
        report = self.judged_with(["None."])
        self.app.verdict(self.job, True, "", self.accept_all(report))
        answer = self.resumed()
        self.assertEqual(answer["state"], "passed")
        self.assertEqual(answer["next"], {"tool": "job_pay", "who": "poster", "why": "delivery 1 passed; pay it"})
        self.assertIsNone(answer["last_fail_reason"])

    def test_a_paid_job_with_a_merge_due_asks_for_the_merge(self):
        report = self.judged_with(["None."])
        self.app.verdict(self.job, True, "", self.accept_all(report))
        self.app.pay(self.job)
        self.assertTrue(self.app.store.load_job(self.job)["merge_due"])
        self.assertEqual(self.next_of(), {"tool": "job_merge", "who": "poster",
                                          "why": "the job is paid and delivery 1 is not merged yet"})
        self.assertEqual([j["id"] for j in self.app.resume()["jobs"]], [self.job])

    def test_a_paid_job_without_the_key_is_finished(self):
        report = self.judged_with(["None."])
        self.app.verdict(self.job, True, "", self.accept_all(report))
        self.app.pay(self.job)
        job = self.app.store.load_job(self.job)
        del job["merge_due"]
        self.app.store.save_job(job)
        self.assertEqual(self.next_of(), {"tool": None, "who": None, "why": "the job is paid for delivery 1"})
        self.assertEqual(self.app.resume(), {"jobs": [], "drafts": []})

    def test_a_closed_job_is_finished(self):
        self.app.close(self.job, "not needed")
        answer = self.resumed()
        self.assertEqual(answer["closed_reason"], "not needed")
        self.assertEqual(answer["next"], {"tool": None, "who": None, "why": "the job is closed: not needed"})
        self.assertEqual(self.app.resume(), {"jobs": [], "drafts": []})

    def test_an_open_question_comes_first(self):
        self.app.question(self.job, "which base?")
        self.app.question(self.job, "which colour?")
        answer = self.resumed()
        self.assertEqual(answer["open_questions"], [{"id": "q1", "text": "which base?"},
                                                    {"id": "q2", "text": "which colour?"}])
        self.assertEqual(answer["next"], {"tool": "job_answer", "who": "poster",
                                          "why": "questions q1, q2 wait for an answer"})
        self.app.answer(self.job, "q1", "the head")
        self.assertEqual(self.resumed()["open_questions"], [{"id": "q2", "text": "which colour?"}])
        self.assertEqual(self.next_of()["why"], "questions q2 wait for an answer")
        self.app.answer(self.job, "q2", "blue")
        self.assertEqual(self.resumed()["open_questions"], [])
        self.assertEqual(self.next_of()["tool"], "job_brief")

    def test_a_passed_job_with_an_open_question_asks_for_the_answer(self):
        report = self.judged_with(["None."])
        self.app.verdict(self.job, True, "", self.accept_all(report))
        self.app.question(self.job, "one more?")
        self.assertEqual(self.resumed()["state"], "passed")
        self.assertEqual(self.next_of()["tool"], "job_answer")

    def test_a_question_beats_a_running_judging_and_a_closed_job_beats_a_question(self):
        self.deliver()
        write_status(self, {"started": time.time(), "pid": 1})
        self.app.question(self.job, "why?")
        self.assertEqual(self.next_of()["tool"], "job_answer")
        write_status(self, {"started": time.time(), "pid": 1, "exit_code": 1})
        self.app.close(self.job, "gone")
        self.assertEqual(self.next_of()["tool"], None)


class JudgingTests(ResumeCase):
    def test_a_running_judging_is_reported(self):
        self.deliver()
        write_status(self, {"started": time.time() - 12, "pid": 1})
        answer = self.resumed()
        seconds = answer["judging"]["seconds"]
        self.assertEqual(sorted(answer["judging"]), ["delivery", "seconds"])
        self.assertEqual(answer["judging"]["delivery"], 1)
        self.assertGreaterEqual(seconds, 12)
        self.assertLess(seconds, 40)
        self.assertEqual(answer["state"], "delivered")
        self.assertEqual(answer["next"]["tool"], "job_judge")
        self.assertEqual(answer["next"]["who"], "poster")
        self.assertRegex(answer["next"]["why"], r"^delivery 1 is being judged, for 1[2-9]\.\d s$|"
                                               r"^delivery 1 is being judged, for [2-3]\d\.\d s$")

    def test_a_heartbeat_keeps_a_judging_running(self):
        self.deliver()
        write_status(self, {"started": time.time() - 500, "heartbeat": time.time(), "pid": 1})
        self.assertEqual(self.resumed()["judging"]["delivery"], 1)
        self.assertEqual(self.next_of()["tool"], "job_judge")

    def test_a_stale_judging_is_failed(self):
        self.deliver()
        write_status(self, {"started": time.time() - 500, "pid": 1})
        answer = self.resumed()
        self.assertEqual(answer["judging"], {"delivery": 1, "failed": True})
        self.assertEqual(answer["next"], {
            "tool": "job_judge", "who": "poster",
            "why": "the judging of delivery 1 failed and is reported; a new judging starts"})

    def test_stale_seconds_decide_staleness(self):
        self.deliver()
        write_status(self, {"started": time.time() - 100, "pid": 1})
        self.assertEqual(self.resumed()["judging"], {"delivery": 1, "failed": True})
        self.app.stale_seconds = 1000
        self.assertEqual(self.resumed()["judging"]["delivery"], 1)
        self.assertNotIn("failed", self.resumed()["judging"])

    def test_an_exit_code_fails_the_judging(self):
        self.deliver()
        write_status(self, {"started": time.time(), "pid": 1, "exit_code": 3})
        self.assertEqual(self.resumed()["judging"], {"delivery": 1, "failed": True})

    def test_a_delivery_with_a_report_is_never_failed(self):
        self.deliver()
        write_status(self, {"started": time.time() - 500, "pid": 1})
        self.app.judge(self.job)
        answer = self.resumed()
        self.assertEqual(answer["state"], "judged")
        self.assertIsNone(answer["judging"])
        self.assertEqual(answer["next"]["tool"], "job_verdict")

    def test_only_the_latest_delivery_counts(self):
        self.deliver()
        write_status(self, {"started": time.time() - 500, "pid": 1})
        self.app.judge(self.job)
        self.app.verdict(self.job, False, "no", [])
        self.deliver()
        answer = self.resumed()
        self.assertIsNone(answer["judging"])
        self.assertEqual(answer["next"]["tool"], "job_judge")
        self.assertEqual(answer["next"]["why"], "delivery 2 has no report yet; judge it")


class ArgumentTests(ResumeCase):
    def test_both_arguments_are_refused(self):
        with self.assertRaisesRegex(LightjobError, "job or repo, not both"):
            self.app.resume(self.job, str(self.repo))
        result = tool_result(self.app, {"name": "job_resume", "arguments": {"job": self.job, "repo": "x"}})
        self.assertTrue(result["isError"])

    def test_an_invalid_or_unknown_job_is_refused_as_status_does(self):
        for bad in ("0", "abc", "99", 7, ""):
            with self.subTest(job=bad):
                with self.assertRaises(LightjobError) as status:
                    self.app.status(bad)
                with self.assertRaises(LightjobError) as resume:
                    self.app.resume(bad)
                self.assertEqual(str(resume.exception), str(status.exception))

    def test_an_empty_state_directory_has_no_jobs(self):
        self.assertEqual(Lightjob(self.base / "none").resume(), {"jobs": [], "drafts": []})
        self.assertEqual(Lightjob(self.base / "none").resume(repo=str(self.repo)), {"jobs": [], "drafts": []})

    def test_an_unreadable_job_raises_as_status_does(self):
        (self.base / "state" / "jobs" / self.job / "job.json").write_text("{broken", encoding="utf-8")
        with self.assertRaises(ValueError) as status:
            self.app.status(self.job)
        with self.assertRaises(ValueError) as single:
            self.app.resume(self.job)
        self.assertEqual(str(single.exception), str(status.exception))
        broken = [{"job": self.job, "error": str(status.exception)}]
        self.assertEqual(self.app.status(), {"jobs": [], "broken": broken})
        self.assertEqual(self.app.resume(), {"jobs": [], "drafts": [], "broken": broken})

    def test_the_tool_schema_has_no_required_argument(self):
        schema = TOOL_NAMES["job_resume"]["inputSchema"]
        self.assertEqual(sorted(schema["properties"]), ["job", "limit", "repo"])
        self.assertNotIn("required", schema)
        self.assertFalse(schema["additionalProperties"])

    def test_the_tool_answers_over_the_server(self):
        listed = tool_result(self.app, {"name": "job_resume", "arguments": {}})
        self.assertFalse(listed["isError"])
        jobs = json.loads(listed["content"][0]["text"])["jobs"]
        self.assertEqual(jobs, [{"id": self.job, "title": "answer", "state": "open",
                                 "repo": str(self.repo.resolve()), "next": self.next_of(), "notes": 0}])
        single = tool_result(self.app, {"name": "job_resume", "arguments": {"job": int(self.job)}})
        self.assertFalse(single["isError"])
        self.assertEqual(json.loads(single["content"][0]["text"])["job"], self.job)
        extra = tool_result(self.app, {"name": "job_resume", "arguments": {"jobs": "1"}})
        self.assertTrue(extra["isError"])


class ListTests(ResumeCase):
    def other(self, job_id, repo, **fields):
        job = self.app.store.load_job(self.job)
        record = {**job, "id": job_id, "repo": str(repo), "title": f"other {job_id}", **fields}
        (self.base / "state" / "jobs" / job_id).mkdir()
        self.app.store.save_job(record)

    def test_jobs_come_in_id_order_with_their_next_action(self):
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        self.other("10", elsewhere)
        self.other("2", elsewhere, closed={"reason": "done", "closed": "now"})
        self.other("3", elsewhere, deliveries=[])
        listed = self.app.resume()["jobs"]
        self.assertEqual([j["id"] for j in listed], ["1", "3", "10"])
        self.assertEqual(sorted(listed[0]), ["id", "next", "notes", "repo", "state", "title"])
        self.assertEqual(listed[1], {"id": "3", "title": "other 3", "state": "open", "repo": str(elsewhere),
                                     "next": self.next_of(), "notes": 0})

    def test_the_repo_filter_ignores_case_and_form(self):
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        self.other("2", elsewhere)
        mine = str(self.repo.resolve())
        forms = [mine, mine.replace("\\", "/"), str(self.repo.parent / ".." / self.repo.parent.name / self.repo.name),
                 mine + os.sep]
        if os.path.splitdrive(mine)[0].lower() == os.path.splitdrive(os.getcwd())[0].lower():
            forms.append(os.path.relpath(mine, os.getcwd()))
        if os.name == "nt":
            forms += [mine.swapcase(), mine.replace("\\", "/").lower()]
        for form in forms:
            with self.subTest(form=form):
                self.assertEqual([j["id"] for j in self.app.resume(repo=form)["jobs"]], [self.job])
        self.assertEqual([j["id"] for j in self.app.resume(repo=str(elsewhere))["jobs"]], ["2"])
        self.assertEqual(self.app.resume(repo=str(self.base))["jobs"], [])

    def test_a_long_title_is_cut_in_the_list(self):
        job = self.app.store.load_job(self.job)
        self.app.store.save_job({**job, "title": "t" * 300})
        title = self.app.resume()["jobs"][0]["title"]
        self.assertEqual(title, "t" * 197 + "...")


class ItemTests(ResumeCase):
    def test_item_texts_are_cut_at_160_characters(self):
        lines = ["- " + "a" * 158, "- " + "b" * 159, "- " + "c" * 400]
        report = self.judged_with(lines)
        items = self.resumed()["open_items"]
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0]["text"], lines[0])
        self.assertEqual(len(items[0]["text"]), 160)
        self.assertEqual(items[1]["text"], lines[1][:157] + "...")
        self.assertEqual(len(items[1]["text"]), 160)
        self.assertEqual(items[2]["text"], lines[2][:157] + "...")
        self.assertEqual(report["open_items"][2]["text"], lines[2])

    def test_refs_are_cut_at_ten(self):
        refs = [f"R{n}" for n in range(1, 13)]
        self.judged_with(["- " + " ".join(refs)])
        item = self.resumed()["open_items"][0]
        self.assertEqual(item["refs"], refs[:10])

    def test_twenty_items_are_listed_in_full(self):
        self.judged_with([f"- item {n}" for n in range(20)])
        answer = self.resumed()
        self.assertEqual(len(answer["open_items"]), 20)
        self.assertNotIn("more_items", answer)
        self.assertIn("20 open items need", answer["next"]["why"])

    def test_more_than_twenty_items_are_counted(self):
        report = self.judged_with([f"- item {n}" for n in range(27)])
        answer = self.resumed()
        self.assertEqual([i["id"] for i in answer["open_items"]], [i["id"] for i in report["open_items"][:20]])
        self.assertEqual(answer["more_items"], 7)
        self.assertIn("27 open items need", answer["next"]["why"])

    def test_one_more_than_twenty(self):
        self.judged_with([f"- item {n}" for n in range(21)])
        self.assertEqual(self.resumed()["more_items"], 1)

    def test_items_leave_with_the_verdict(self):
        report = self.judged_with(["- one"])
        self.app.verdict(self.job, False, "no", [])
        answer = self.resumed()
        self.assertEqual(answer["open_items"], [])
        self.assertNotIn("more_items", answer)
        self.assertEqual(len(report["open_items"]), 1)


class BoundTests(ResumeCase):
    def test_the_longest_judged_answer_fits(self):
        for _ in range(9):
            self.deliver()
            self.app.verdict(self.job, False, "f" * 2000, [])
        for n in range(10):
            self.app.question(self.job, "q" * 500)
        job = self.app.store.load_job(self.job)
        self.app.store.save_job({**job, "title": "T" * 1000})
        self.judged_with(["- R1 R2 R3 R4 R5 R6 R7 R8 R9 R10 R11 " + "x" * 2000 for _ in range(50)])
        answer = self.resumed()
        self.assertEqual(answer["rounds"], 10)
        self.assertEqual(len(answer["open_items"]), 20)
        self.assertEqual(answer["more_items"], 30)
        self.assertEqual(len(answer["title"]), 200)
        self.assertEqual(len(answer["last_fail_reason"]), 300)
        self.assertEqual([len(q["text"]) for q in answer["open_questions"]], [200] * 10)
        self.assertEqual(answer["last_fail_reason"], "f" * 297 + "...")
        text = dumps(answer)
        self.assertLessEqual(len(text), BOUND)
        listed = tool_result(self.app, {"name": "job_resume", "arguments": {"job": self.job}})
        self.assertEqual(listed["content"][0]["text"], text)

    def test_the_longest_closed_answer_fits(self):
        for _ in range(9):
            self.deliver()
            self.app.verdict(self.job, False, "f" * 2000, [])
        for n in range(10):
            self.app.question(self.job, "q" * 500)
        job = self.app.store.load_job(self.job)
        self.app.store.save_job({**job, "title": "T" * 1000})
        self.app.close(self.job, "c" * 2000)
        answer = self.resumed()
        self.assertEqual(answer["closed_reason"], "c" * 297 + "...")
        self.assertEqual(answer["next"]["why"], "the job is closed: " + "c" * 297 + "...")
        self.assertLessEqual(len(dumps(answer)), BOUND)


class ReadOnlyTests(ResumeCase):
    def test_resume_changes_no_file_and_starts_no_process(self):
        def refuse(*args, **options):
            raise AssertionError("resume started a process")

        self.app.popen = refuse
        root = self.base / "state"
        self.app.question(self.job, "why?")
        self.judged_with(["- one", "- two"])
        write_status(self, {"started": time.time() - 500, "pid": 1})
        before = snapshot(root)
        self.assertTrue(before)
        self.resumed()
        self.app.resume()
        self.app.resume(repo=str(self.repo))
        tool_result(self.app, {"name": "job_resume", "arguments": {"job": self.job}})
        self.assertEqual(snapshot(root), before)
        write_status(self, {"started": time.time(), "pid": 1})
        before = snapshot(root)
        self.resumed()
        self.assertEqual(snapshot(root), before)
        self.assertEqual(self.app.children, {})


class MergeDueTests(test_merge.MergeCase):
    def due(self):
        return self.app.store.load_job(self.job).get("merge_due")

    def test_pay_then_merge(self):
        self.app.pay(self.job)
        self.assertIs(self.due(), True)
        self.assertEqual(self.app.resume(self.job)["next"]["tool"], "job_merge")
        self.assertEqual([j["id"] for j in self.app.resume()["jobs"]], [self.job])
        self.assertTrue(self.app.merge(self.job)["merged"])
        self.assertIs(self.due(), False)
        self.assertEqual(self.app.resume(self.job)["next"], {
            "tool": None, "who": None, "why": "the job is paid for delivery 1"})
        self.assertEqual(self.app.resume(), {"jobs": [], "drafts": []})

    def test_merge_then_pay(self):
        self.assertTrue(self.app.merge(self.job)["merged"])
        self.assertIs(self.due(), False)
        self.app.pay(self.job)
        self.assertIs(self.due(), False)
        self.assertEqual(self.app.resume(), {"jobs": [], "drafts": []})

    def test_a_failed_merge_leaves_the_merge_due(self):
        self.step(test_merge.EXIT_3)
        self.assertFalse(self.app.merge(self.job)["merged"])
        self.assertNotIn("merge_due", self.app.store.load_job(self.job))
        self.app.pay(self.job)
        self.assertIs(self.due(), True)
        self.assertEqual(self.app.resume(self.job)["next"]["tool"], "job_merge")
        self.step(test_merge.ANSWER_STEP)
        self.assertTrue(self.app.merge(self.job)["merged"])
        self.assertIs(self.due(), False)

    def test_a_refused_second_merge_changes_nothing(self):
        self.app.pay(self.job)
        self.assertTrue(self.app.merge(self.job)["merged"])
        with self.assertRaises(LightjobError):
            self.app.merge(self.job)
        self.assertIs(self.due(), False)

    def test_a_job_without_the_key_has_no_merge_due(self):
        self.app.pay(self.job)
        job = self.app.store.load_job(self.job)
        del job["merge_due"]
        self.app.store.save_job(job)
        self.assertEqual(self.app.resume(), {"jobs": [], "drafts": []})
        self.assertIsNone(self.app.resume(self.job)["next"]["tool"])

    def test_pay_keeps_its_answer(self):
        paid = self.app.pay(self.job)
        self.assertNotIn("merge_due", paid)
        ledger = json.loads((self.base / "state" / "ledger.json").read_text(encoding="utf-8"))
        self.assertNotIn("merge_due", ledger["payments"][0])
        self.assertNotIn("merge_due", self.app.store.load_job(self.job)["payment"])
        merged = self.app.merge(self.job)
        self.assertNotIn("merge_due", merged)


if __name__ == "__main__":
    unittest.main()
