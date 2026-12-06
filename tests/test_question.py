import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lightjob.jobs import Lightjob
from lightjob.server import judge_answer, tool_result
from lightjob.store import LightjobError, sha256_bytes, sha256_file
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import GATE_ANSWER, JobCase, git, head_of, load_tests, make_spec

GATE_43 = GATE_ANSWER.replace("== 42", "== 43")
REQUIREMENTS_43 = ("## Requirements", "", "R1: answer() returns 43.", "")
APP_V2 = "def answer():\n    return 0\n\n\ndef extra():\n    return 1\n"


def utc(text):
    when = datetime.fromisoformat(text)
    assert when.utcoffset() == timedelta(0), text
    return when


class QuestionCase(JobCase):
    def amend(self, spec_text=None, app_text=APP_V2):
        (self.repo / "docs" / "spec.md").write_text(
            spec_text or make_spec([GATE_43], requirements=REQUIREMENTS_43), encoding="utf-8")
        (self.repo / "src" / "app.py").write_text(app_text, encoding="utf-8")
        git(["commit", "--quiet", "-am", "spec v2"], self.repo)
        return head_of(self.repo)

    def stored(self):
        return self.app.store.load_job(self.job)

    def call(self, name, **arguments):
        result = tool_result(self.app, {"name": name, "arguments": {"job": self.job, **arguments}})
        return result["isError"], result["content"][0]["text"]


class QuestionTests(QuestionCase):
    def test_questions_get_numbered_ids_text_and_utc_time(self):
        before = datetime.now(timezone.utc).replace(microsecond=0)
        first = self.app.question(self.job, "  Is 42 an int?  ")
        second = self.app.question(self.job, "May I add a helper?")
        after = datetime.now(timezone.utc)
        self.assertEqual(first, {"job": self.job, "question": {"id": "q1", "text": "Is 42 an int?",
                                                               "asked": first["question"]["asked"], "answer": None}})
        self.assertEqual(second["question"]["id"], "q2")
        self.assertTrue(before <= utc(first["question"]["asked"]) <= after)
        self.assertEqual([q["id"] for q in self.stored()["questions"]], ["q1", "q2"])

    def test_question_needs_text(self):
        for text in ("", "  ", None, 4):
            with self.assertRaisesRegex(LightjobError, "^text must be a non-empty string$"):
                self.app.question(self.job, text)
        self.assertNotIn("questions", self.stored())

    def test_question_is_refused_for_a_closed_or_paid_job(self):
        job = self.stored()
        self.app.store.save_job({**job, "payment": {"amount": 10}})
        with self.assertRaisesRegex(LightjobError, f"^job {self.job} is paid and closed; "):
            self.app.question(self.job, "too late?")
        with self.assertRaisesRegex(LightjobError, f"^job {self.job} is paid and closed; "):
            self.app.answer(self.job, "q1", "late")
        self.app.store.save_job(job)
        self.app.close(self.job, "stop")
        with self.assertRaisesRegex(LightjobError, f"^job {self.job} is closed: stop$"):
            self.app.question(self.job, "closed?")
        self.assertNotIn("questions", self.stored())

    def test_open_question_blocks_a_pass_until_answered(self):
        self.app.question(self.job, "first?")
        self.app.question(self.job, "second?")
        self.app.deliver(self.job, self.delivery(self.good_files()))
        self.app.judge(self.job)
        with self.assertRaisesRegex(LightjobError, "^a pass is refused: open questions: q1, q2; "):
            self.app.verdict(self.job, True, "", [])
        self.app.answer(self.job, "q1", "yes")
        with self.assertRaisesRegex(LightjobError, "^a pass is refused: open questions: q2; "):
            self.app.verdict(self.job, True, "", [])
        self.assertEqual(self.stored()["verdicts"], [])
        self.app.answer(self.job, "q2", "no")
        self.assertTrue(self.app.verdict(self.job, True, "", [])["verdict"]["pass"])

    def test_a_fail_is_allowed_while_a_question_is_open(self):
        self.app.question(self.job, "open?")
        self.app.deliver(self.job, self.delivery(self.good_files()))
        self.assertFalse(self.app.verdict(self.job, False, "not yet", [])["verdict"]["pass"])


class AnswerTests(QuestionCase):
    def test_answer_without_a_spec_records_the_text_and_current_version(self):
        self.app.question(self.job, "Is 42 an int?")
        (self.app.store.job_dir(self.job) / "mutants.json").write_text("{}", encoding="utf-8")
        before = datetime.now(timezone.utc).replace(microsecond=0)
        answered = self.app.answer(self.job, "q1", "  Yes.  ")
        self.assertEqual(answered["version"], 1)
        answer = answered["question"]["answer"]
        self.assertEqual(answer["text"], "Yes.")
        self.assertEqual(answer["version"], 1)
        self.assertTrue(before <= utc(answer["answered"]) <= datetime.now(timezone.utc))
        job = self.stored()
        self.assertEqual(job["questions"][0]["answer"], answer)
        self.assertEqual(len(job["versions"]), 1)
        self.assertTrue((self.app.store.job_dir(self.job) / "mutants.json").is_file())

    def test_answer_refuses_unknown_and_answered_ids(self):
        self.app.question(self.job, "Is 42 an int?")
        with self.assertRaisesRegex(LightjobError, f"^job {self.job} has no question 'q2'$"):
            self.app.answer(self.job, "q2", "no such")
        self.app.answer(self.job, "q1", "Yes.")
        with self.assertRaisesRegex(LightjobError, f"^question q1 of job {self.job} is already answered$"):
            self.app.answer(self.job, "q1", "Again.")
        self.assertEqual(self.stored()["questions"][0]["answer"]["text"], "Yes.")

    def test_answer_needs_text(self):
        self.app.question(self.job, "Is 42 an int?")
        with self.assertRaisesRegex(LightjobError, "^text must be a non-empty string$"):
            self.app.answer(self.job, "q1", " ")
        self.assertIsNone(self.stored()["questions"][0]["answer"])

    def test_spec_and_commit_go_together(self):
        self.app.question(self.job, "Is 42 an int?")
        commit = self.amend()
        for spec, sha in (("docs/spec.md", None), (None, commit)):
            with self.assertRaisesRegex(LightjobError, "^spec and commit go together"):
                self.app.answer(self.job, "q1", "see v2", spec, sha)
        job = self.stored()
        self.assertIsNone(job["questions"][0]["answer"])
        self.assertEqual(len(job["versions"]), 1)

    def test_a_bad_new_version_is_refused_and_the_job_is_kept(self):
        self.app.question(self.job, "Is 42 an int?")
        before = self.stored()
        commit = self.amend(make_spec([GATE_43], requirements=()))
        with self.assertRaisesRegex(LightjobError, "no ## Requirements section"):
            self.app.answer(self.job, "q1", "see v2", "docs/spec.md", commit)
        with self.assertRaisesRegex(LightjobError, "does not exist"):
            self.app.answer(self.job, "q1", "see v2", "docs/spec.md", "f" * 40)
        (self.repo / "docs" / "spec.md").write_text("changed\n", encoding="utf-8")
        with self.assertRaisesRegex(LightjobError, "differs from its version in commit"):
            self.app.answer(self.job, "q1", "see v2", "docs/spec.md", commit)
        self.assertEqual(self.stored(), before)

    def test_new_version_records_its_fields_and_clears_the_mutant_cache(self):
        self.app.question(self.job, "Should it be 43?")
        cache = self.app.store.job_dir(self.job) / "mutants.json"
        cache.write_text("{}", encoding="utf-8")
        first = self.stored()["versions"][0]
        commit = self.amend()
        before = datetime.now(timezone.utc).replace(microsecond=0)
        answered = self.app.answer(self.job, "q1", "Yes, 43.", "docs/spec.md", commit)
        self.assertEqual(answered["version"], 2)
        self.assertEqual(answered["question"]["answer"]["version"], 2)
        self.assertFalse(cache.exists())
        job = self.stored()
        self.assertEqual(job["id"], self.job)
        self.assertEqual(job["bounty"], 10)
        self.assertEqual(job["versions"][0], first)
        version = job["versions"][1]
        self.assertEqual(sorted(version), ["commit", "commit_sha256", "path", "pinned", "rel", "sha256"])
        self.assertEqual(version["commit"], commit)
        self.assertEqual(version["rel"], "docs/spec.md")
        self.assertEqual(Path(version["path"]), (self.repo / "docs" / "spec.md").resolve())
        self.assertNotEqual(version["sha256"], first["sha256"])
        self.assertEqual(version["sha256"], sha256_file(self.repo / "docs" / "spec.md"))
        self.assertEqual(version["commit_sha256"],
                         sha256_bytes(Lightjob._committed_spec(self.repo, commit, "docs/spec.md")))
        self.assertTrue(before <= utc(version["pinned"]) <= datetime.now(timezone.utc))
        self.assertEqual(job["commit"], commit)
        self.assertEqual(job["spec"], {key: version[key] for key in ("path", "rel", "sha256", "commit_sha256")})
        self.assertEqual(utc(job["created"]), utc(first["pinned"]))

    def test_post_records_one_version(self):
        job = self.stored()
        self.assertEqual(len(job["versions"]), 1)
        version = job["versions"][0]
        self.assertEqual(version["commit"], self.commit)
        self.assertEqual(version["pinned"], job["created"])
        self.assertEqual({key: version[key] for key in ("rel", "sha256", "commit_sha256")},
                         {key: job["spec"][key] for key in ("rel", "sha256", "commit_sha256")})


class AmendmentTests(QuestionCase):
    def test_deliveries_before_and_after_an_amendment_are_judged_against_their_own_version(self):
        self.app.question(self.job, "Should it be 43?")
        first = self.app.deliver(self.job, self.delivery(self.good_files()))["delivery"]
        self.assertEqual(first["version"], 1)
        old_commit = self.commit
        commit = self.amend()
        self.app.answer(self.job, "q1", "Yes, 43.", "docs/spec.md", commit)
        versions = self.stored()["versions"]
        report = self.app.judge(self.job)
        self.assertTrue(report["passed"], report["checks"])
        self.assertEqual(report["spec_version"], 1)
        self.assertEqual(report["spec_sha256"], versions[0]["sha256"])
        self.assertEqual(report["commit"], old_commit)
        self.app.verdict(self.job, False, "the spec moved to 43", [])

        self.commit = commit
        second = self.app.deliver(self.job, self.delivery({"src/app.py": APP_V2.replace("return 0", "return 43")}))
        self.assertEqual(second["delivery"]["version"], 2)
        report = self.app.judge(self.job)
        self.assertTrue(report["passed"], report["checks"])
        self.assertEqual(report["spec_version"], 2)
        self.assertEqual(report["spec_sha256"], versions[1]["sha256"])
        self.assertEqual(report["commit"], commit)
        self.assertEqual(report["checks"]["scope"]["paths"], ["src/app.py"])
        self.assertTrue(self.app.verdict(self.job, True, "", [])["verdict"]["pass"])

    def test_the_current_version_is_checked_against_the_file_on_disk(self):
        self.app.question(self.job, "Should it be 43?")
        commit = self.amend()
        self.app.answer(self.job, "q1", "Yes, 43.", "docs/spec.md", commit)
        self.commit = commit
        self.app.deliver(self.job, self.delivery({"src/app.py": APP_V2.replace("return 0", "return 43")}))
        spec = self.repo / "docs" / "spec.md"
        spec.write_text(spec.read_text(encoding="utf-8") + "\nmore\n", encoding="utf-8")
        with self.assertRaisesRegex(LightjobError, "sha256 mismatch: .*spec.md is now"):
            self.app.judge(self.job)

    def test_an_old_version_is_checked_against_its_commit(self):
        self.app.question(self.job, "Should it be 43?")
        self.app.deliver(self.job, self.delivery(self.good_files()))
        commit = self.amend()
        self.app.answer(self.job, "q1", "Yes, 43.", "docs/spec.md", commit)
        job = self.stored()
        job["versions"][0]["commit_sha256"] = "0" * 64
        self.app.store.save_job(job)
        with self.assertRaisesRegex(LightjobError, f"^spec sha256 mismatch: docs/spec.md at {self.commit} is now "):
            self.app.judge(self.job)

    def test_brief_and_status_show_questions_and_versions(self):
        self.app.question(self.job, "Should it be 43?")
        self.app.question(self.job, "Any helper?")
        status = self.app.status(self.job)
        self.assertEqual([q["answer"] for q in status["questions"]], ["open", "open"])
        self.assertEqual(status["versions"], [{"n": 1, "commit": self.commit, "pinned": self.stored()["created"],
                                               "sha256": self.stored()["spec"]["sha256"]}])
        self.assertNotIn("versions", self.app.brief(self.job))
        commit = self.amend()
        self.app.answer(self.job, "q1", "Yes, 43.", "docs/spec.md", commit)
        job = self.stored()
        rows = [{"n": n, "commit": v["commit"], "pinned": v["pinned"], "sha256": v["sha256"]}
                for n, v in enumerate(job["versions"], start=1)]
        questions = [{"id": "q1", "text": "Should it be 43?", "asked": job["questions"][0]["asked"],
                      "answer": "Yes, 43."},
                     {"id": "q2", "text": "Any helper?", "asked": job["questions"][1]["asked"], "answer": "open"}]
        brief = self.app.brief(self.job)
        self.assertEqual(brief["questions"], questions)
        self.assertEqual(brief["versions"], rows)
        self.assertEqual(brief["commit"], commit)
        self.assertEqual(brief["base"], commit)
        self.assertEqual(brief["spec_sha256"], job["versions"][1]["sha256"])
        self.assertEqual(brief["requirements"], [{"id": "R1", "text": "answer() returns 43."}])
        self.assertEqual(brief["gate"]["commands"], [GATE_43])
        self.assertEqual(brief["scope"], ["src/**"])
        self.assertTrue(brief["deliver"]["text"].startswith(f"Build on commit {commit}. "))
        status = self.app.status(self.job)
        self.assertEqual(status["questions"], questions)
        self.assertEqual(status["versions"], rows)

    def test_job_gate_runs_the_current_versions_gate(self):
        self.app.question(self.job, "Should it be 43?")
        commit = self.amend(app_text=APP_V2.replace("return 0", "return 43"))
        self.assertNotEqual(self.app.gate(self.job, str(self.repo))["commands"][0][0], 0)
        self.app.answer(self.job, "q1", "Yes, 43.", "docs/spec.md", commit)
        self.assertEqual(self.app.gate(self.job, str(self.repo))["commands"][0][0], 0)


class OldLedgerTests(QuestionCase):
    def old_job(self):
        job = self.stored()
        del job["versions"]
        self.app.store.save_job(job)
        return job

    def test_a_job_without_versions_or_questions_has_one_version_and_works(self):
        job = self.old_job()
        status = self.app.status(self.job)
        self.assertEqual(status["questions"], [])
        self.assertEqual(status["versions"], [{"n": 1, "commit": self.commit, "pinned": job["created"],
                                               "sha256": job["spec"]["sha256"]}])
        brief = self.app.brief(self.job)
        self.assertNotIn("questions", brief)
        self.assertNotIn("versions", brief)
        self.assertEqual(brief["commit"], self.commit)
        self.assertEqual(Lightjob.versions(job), [{**job["spec"], "commit": self.commit, "pinned": job["created"]}])
        delivered = self.app.deliver(self.job, self.delivery(self.good_files()))["delivery"]
        self.assertEqual(delivered["version"], 1)
        old = self.stored()
        del old["deliveries"][0]["version"]
        self.app.store.save_job(old)
        report = self.app.judge(self.job)
        self.assertTrue(report["passed"], report["checks"])
        self.assertEqual(report["spec_version"], 1)
        self.assertEqual(report["commit"], self.commit)
        self.assertTrue(self.app.verdict(self.job, True, "", [])["verdict"]["pass"])
        self.assertEqual(self.app.pay(self.job)["amount"], 10)
        self.assertNotIn("versions", self.stored())

    def test_an_old_job_takes_a_question_and_a_new_version(self):
        self.old_job()
        self.assertEqual(self.app.question(self.job, "43?")["question"]["id"], "q1")
        commit = self.amend()
        self.assertEqual(self.app.answer(self.job, "q1", "Yes.", "docs/spec.md", commit)["version"], 2)
        job = self.stored()
        self.assertEqual([v["commit"] for v in job["versions"]], [self.commit, commit])


class OpenItemTests(QuestionCase):
    def test_every_open_item_has_file_and_text(self):
        files = {"src/app.py": "def answer():\n    # TODO later\n    return 42\n"}
        notes = "# Notes\n\n## Deviations\n\nR1: kept 42\n"
        self.app.question(self.job, "Should it be 43?")
        commit = self.amend(make_spec([GATE_ANSWER], requirements=REQUIREMENTS_43), "def answer():\n    return 0\n")
        self.app.answer(self.job, "q1", "No, keep 42.", "docs/spec.md", commit)
        self.commit = commit
        self.app.deliver(self.job, self.delivery(files, notes=notes))
        report = self.app.judge(self.job)
        self.assertEqual(sorted({i["kind"] for i in report["open_items"]}), ["comment", "deviation", "shortcut"])
        for item in report["open_items"]:
            self.assertIsInstance(item["file"], str)
            self.assertIsInstance(item["text"], str)
        self.assertEqual(len(judge_answer(report)["open_items"]), len(report["open_items"]))


class ToolTests(QuestionCase):
    def test_question_and_answer_tools(self):
        error, text = self.call("job_question", text="Should it be 43?")
        self.assertFalse(error)
        self.assertEqual(json.loads(text)["question"]["id"], "q1")
        commit = self.amend()
        error, text = self.call("job_answer", question="q1", text="Yes.", spec="docs/spec.md", commit=commit)
        self.assertFalse(error, text)
        self.assertEqual(json.loads(text)["version"], 2)
        self.assertEqual(self.stored()["commit"], commit)

    def test_answer_tool_needs_question_and_text(self):
        error, text = self.call("job_answer", text="Yes.")
        self.assertTrue(error)
        self.assertEqual(text, "job_answer needs the argument(s) question")
        error, text = self.call("job_question")
        self.assertTrue(error)
        self.assertEqual(text, "job_question needs the argument(s) text")
        error, text = self.call("job_answer", question="q1", text="Yes.", spec="docs/spec.md")
        self.assertTrue(error)
        self.assertTrue(text.startswith("spec and commit go together"))

