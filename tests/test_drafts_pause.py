import hashlib
import json
import os
import sys
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from lightjob.jobs import Lightjob
from lightjob.server import TOOL_NAMES, tool_result
from lightjob.store import LightjobError, write_atomic
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import GATE_ANSWER, load_tests
from test_resume import ResumeCase

SPEC = "docs/spec.md"
KEYS = ["commit", "linted", "rel", "repo", "warnings"]


def key_of(repo, rel):
    text = os.path.normcase(str(Path(repo).resolve())) + "\n" + rel
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def at(second):
    return lambda: datetime(2030, 1, 1, 0, 0, second, 123456, tzinfo=timezone.utc)


class DraftCase(ResumeCase):
    gate_lines = [GATE_ANSWER, "mutants: off"]

    def drafts_dir(self):
        return self.base / "state" / "drafts"

    def draft_files(self):
        folder = self.drafts_dir()
        return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []

    def lint(self, repo=None):
        return self.app.lint(SPEC, str(self.repo) if repo is None else repo, self.commit)

    def post(self):
        return self.app.post(SPEC, str(self.repo), self.commit, 5, "again")

    def own_path(self):
        return self.drafts_dir() / (key_of(self.repo, SPEC) + ".json")

    def plant(self, name, value, raw=None):
        folder = self.drafts_dir()
        folder.mkdir(parents=True, exist_ok=True)
        data = raw if raw is not None else json.dumps(value).encode("utf-8")
        write_atomic(folder / name, data)

    def draft(self, repo, rel, linted, commit="c", warnings=0):
        return {"repo": str(repo), "rel": rel, "commit": commit, "linted": linted, "warnings": warnings}


class RecordTests(DraftCase):
    def test_lint_writes_the_draft_file(self):
        self.app.clock = at(7)
        warnings = self.lint()
        self.assertEqual(self.draft_files(), [key_of(self.repo, SPEC) + ".json"])
        stored = json.loads(self.own_path().read_text(encoding="utf-8"))
        self.assertEqual(stored, {"repo": str(self.repo.resolve()), "rel": SPEC, "commit": self.commit,
                                  "linted": "2030-01-01T00:00:07.123456+00:00", "warnings": len(warnings)})

    def test_the_warning_count_is_the_number_of_warnings(self):
        with open(self.repo / SPEC, "a", encoding="utf-8") as handle:
            handle.write("\nAn uncommitted line.\n")
        warnings = self.lint()
        self.assertIn("uncommitted", [w["code"] for w in warnings])
        stored = json.loads(self.own_path().read_text(encoding="utf-8"))
        self.assertEqual(stored["warnings"], len(warnings))

    def test_a_second_lint_replaces_the_first(self):
        self.app.clock = at(1)
        self.lint()
        self.app.clock = at(9)
        self.lint()
        self.assertEqual(self.draft_files(), [key_of(self.repo, SPEC) + ".json"])
        stored = json.loads(self.own_path().read_text(encoding="utf-8"))
        self.assertEqual(stored["linted"], "2030-01-01T00:00:09.123456+00:00")

    def test_the_answer_is_the_same_with_and_without_a_draft(self):
        first = self.lint()
        self.assertEqual(len(self.draft_files()), 1)
        second = self.lint()
        self.assertEqual(first, second)
        self.assertIsInstance(first, list)
        result = tool_result(self.app, {"name": "job_lint", "arguments": {"spec": SPEC, "repo": str(self.repo),
                                                                          "commit": self.commit}})
        self.assertEqual(json.loads(result["content"][0]["text"]), first)

    def test_other_spellings_of_the_repo_share_the_file(self):
        self.lint()
        forms = [str(self.repo) + os.sep, str(self.repo.parent / ".." / self.repo.parent.name / self.repo.name)]
        for form in forms:
            with self.subTest(form=form):
                self.lint(form)
                self.assertEqual(self.draft_files(), [key_of(self.repo, SPEC) + ".json"])

    @unittest.skipUnless(os.name == "nt", "letter case and separators matter on Windows only")
    def test_other_case_and_slashes_share_the_file_on_windows(self):
        mine = str(self.repo.resolve())
        self.lint()
        for form in (mine.swapcase(), mine.replace("\\", "/"), mine.replace("\\", "/").lower()):
            with self.subTest(form=form):
                self.lint(form)
                self.assertEqual(self.draft_files(), [key_of(self.repo, SPEC) + ".json"])

    def test_a_refused_lint_leaves_no_draft(self):
        with self.assertRaises(LightjobError):
            self.app.lint(SPEC, str(self.repo), "nosuchref")
        self.assertEqual(self.draft_files(), [])


class PostTests(DraftCase):
    def test_post_removes_its_draft(self):
        self.lint()
        self.assertEqual(len(self.draft_files()), 1)
        answer = self.post()
        self.assertEqual(self.draft_files(), [])
        self.assertNotIn("draft_left", answer)
        self.assertEqual(answer["state"], "open")

    def test_post_keeps_the_draft_of_another_spec(self):
        self.plant("other.json", self.draft(self.repo.resolve(), "docs/other.md", "2030"))
        self.lint()
        self.post()
        self.assertEqual(self.draft_files(), ["other.json"])

    def test_post_without_a_draft_is_no_error(self):
        answer = self.post()
        self.assertNotIn("draft_left", answer)
        self.assertEqual(sorted(answer), ["bounty", "id", "rounds", "state", "title", "warnings"])
        self.assertEqual(self.app.store.load_job(answer["id"])["title"], "again")

    def test_a_draft_that_cannot_be_removed_is_named(self):
        self.lint()
        path = self.own_path()
        real = os.remove

        def remove(target, *args, **kwargs):
            if Path(target) == path:
                raise PermissionError("locked")
            return real(target, *args, **kwargs)

        proxy = types.SimpleNamespace(**{**{n: getattr(os, n) for n in dir(os)}, "remove": remove})
        with mock.patch("lightjob.jobs.os", proxy):
            answer = self.post()
        self.assertEqual(answer["draft_left"], str(path))
        self.assertEqual(answer["state"], "open")
        self.assertTrue(path.is_file())
        self.assertEqual(self.app.store.load_job(answer["id"])["title"], "again")

    def test_the_draft_is_removed_after_the_job_is_saved(self):
        self.lint()
        seen = []
        real = self.app.store.save_job

        def save(job):
            real(job)
            seen.append(self.own_path().is_file())

        self.app.store.save_job = save
        self.post()
        self.assertEqual(seen, [True])
        self.assertEqual(self.draft_files(), [])


class ListTests(DraftCase):
    def test_drafts_come_by_time_then_repo_then_rel(self):
        other = self.base / "other"
        other.mkdir()
        mine = self.repo.resolve()
        rows = [self.draft(other, "b.md", "2030-01-02"), self.draft(mine, "b.md", "2030-01-02"),
                self.draft(mine, "a.md", "2030-01-02"), self.draft(mine, "z.md", "2030-01-01", "x", 3)]
        for n, row in enumerate(rows):
            self.plant(f"d{n}.json", row)
        listed = self.app.resume()["drafts"]
        expected = [rows[3], *sorted(rows[:3], key=lambda r: (r["repo"], r["rel"]))]
        self.assertEqual([{k: v for k, v in d.items() if k != "missing"} for d in listed], expected)
        self.assertEqual([d["rel"] for d in listed], ["z.md", "a.md", "b.md", "b.md"])
        self.assertEqual([d["repo"] for d in listed[2:]], sorted([str(mine), str(other)]))

    def test_a_listed_draft_has_exactly_its_five_keys(self):
        self.app.clock = at(5)
        self.lint()
        listed = self.app.resume()["drafts"]
        self.assertEqual(len(listed), 1)
        self.assertEqual(sorted(listed[0]), KEYS)
        self.assertEqual(listed[0]["linted"], "2030-01-01T00:00:05.123456+00:00")

    def test_the_repo_filter_matches_like_jobs(self):
        other = self.base / "other"
        other.mkdir()
        self.plant("o.json", self.draft(other, "docs/spec.md", "2030"))
        self.lint()
        mine = str(self.repo.resolve())
        self.assertEqual(len(self.app.resume()["drafts"]), 2)
        for form in (mine, mine + os.sep, mine.replace("\\", "/")):
            with self.subTest(form=form):
                listed = self.app.resume(repo=form)["drafts"]
                self.assertEqual([d["repo"] for d in listed], [mine])
        self.assertEqual([d["repo"] for d in self.app.resume(repo=str(other))["drafts"]], [str(other)])
        self.assertEqual(self.app.resume(repo=str(self.base))["drafts"], [])

    def test_a_draft_that_is_not_json_is_skipped(self):
        self.lint()
        self.plant("bad.json", None, raw=b"{broken")
        self.plant("empty.json", None, raw=b"")
        self.assertEqual(len(self.draft_files()), 3)
        self.assertEqual([d["rel"] for d in self.app.resume()["drafts"]], [SPEC])

    def test_a_draft_without_its_spec_is_missing(self):
        self.lint()
        self.plant("gone.json", self.draft(self.repo.resolve(), "docs/gone.md", "2031"))
        listed = self.app.resume()["drafts"]
        by_rel = {d["rel"]: d for d in listed}
        self.assertNotIn("missing", by_rel[SPEC])
        self.assertIs(by_rel["docs/gone.md"]["missing"], True)

    def test_the_tool_answers_drafts(self):
        self.lint()
        result = tool_result(self.app, {"name": "job_resume", "arguments": {}})
        answer = json.loads(result["content"][0]["text"])
        self.assertEqual([d["rel"] for d in answer["drafts"]], [SPEC])
        self.assertIn("drafts", TOOL_NAMES["job_resume"]["description"])
        self.assertIn("paused", TOOL_NAMES["job_resume"]["description"])


class PauseCase(DraftCase):
    def close(self, paused=True, reason="later"):
        return self.app.close(self.job, reason, paused)

    def failed(self):
        self.deliver()
        self.app.judge(self.job)
        self.app.verdict(self.job, False, "not yet", [])

    def stored(self):
        return self.app.store.load_job(self.job)


class CloseTests(PauseCase):
    def test_paused_must_be_a_bool(self):
        for value in ("yes", 1, 0, None, [], "true"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(LightjobError, "paused"):
                    self.app.close(self.job, "later", value)
                self.assertEqual(self.app.state(self.stored()), "open")

    def test_the_tool_refuses_a_non_bool(self):
        for value in ("yes", 1):
            result = tool_result(self.app, {"name": "job_close", "arguments": {"job": self.job, "reason": "r",
                                                                              "paused": value}})
            self.assertTrue(result["isError"])
            self.assertIn("paused", result["content"][0]["text"])
        self.assertIn("paused", TOOL_NAMES["job_close"]["inputSchema"]["properties"])
        self.assertEqual(TOOL_NAMES["job_close"]["inputSchema"]["properties"]["paused"]["type"], "boolean")

    def test_a_paused_close_is_recorded_and_stays_closed(self):
        answer = self.close()
        self.assertEqual(answer["state"], "closed")
        closed = self.stored()["closed"]
        self.assertIs(closed["paused"], True)
        self.assertEqual(closed["reason"], "later")
        self.assertEqual(self.app.state(self.stored()), "closed")
        self.assertEqual(self.app.status()["jobs"][0]["state"], "closed")
        with self.assertRaisesRegex(LightjobError, "is closed"):
            self.deliver()
        with self.assertRaisesRegex(LightjobError, "is closed"):
            self.app.question(self.job, "why")

    def test_a_plain_close_has_no_paused_key(self):
        self.assertEqual(self.app.close(self.job, "done")["state"], "closed")
        self.assertEqual(sorted(self.stored()["closed"]), ["closed", "reason"])
        self.assertEqual(self.app.close.__defaults__, (False,))

    def test_the_tool_pauses(self):
        result = tool_result(self.app, {"name": "job_close", "arguments": {"job": self.job, "reason": "r",
                                                                          "paused": True}})
        self.assertFalse(result["isError"])
        self.assertIs(self.stored()["closed"]["paused"], True)


class ReopenTests(PauseCase):
    def test_an_open_job_is_refused(self):
        with self.assertRaisesRegex(LightjobError, "is open"):
            self.app.reopen(self.job)

    def test_a_paid_job_is_refused(self):
        self.deliver()
        self.app.judge(self.job)
        self.app.verdict(self.job, True, "", [])
        self.app.pay(self.job)
        with self.assertRaisesRegex(LightjobError, "is paid"):
            self.app.reopen(self.job)
        self.assertEqual(self.app.state(self.stored()), "paid")

    def test_a_job_closed_without_pause_is_refused(self):
        self.close(paused=False)
        with self.assertRaisesRegex(LightjobError, "not paused"):
            self.app.reopen(self.job)
        self.assertEqual(self.app.state(self.stored()), "closed")
        self.assertNotIn("reopened", self.stored())

    def test_a_paused_open_job_comes_back_open(self):
        self.close(reason="away")
        answer = self.app.reopen(self.job)
        self.assertEqual(answer, {"id": self.job, "title": "answer", "state": "open", "rounds": 0, "bounty": 10})
        stored = self.stored()
        self.assertNotIn("closed", stored)
        self.assertEqual(len(stored["reopened"]), 1)
        entry = stored["reopened"][0]
        self.assertEqual(sorted(entry), ["closed", "paused", "reason", "reopened"])
        self.assertEqual((entry["reason"], entry["paused"]), ("away", True))
        self.assertEqual(entry["reopened"][-6:], "+00:00")
        self.assertEqual(self.app.state(stored), "open")

    def test_a_paused_failed_job_takes_a_new_delivery(self):
        self.failed()
        self.close()
        self.assertEqual(self.app.reopen(self.job)["state"], "failed")
        self.assertEqual(self.app.resume(self.job)["next"]["tool"], "job_deliver")
        self.app.deliver(self.job, self.delivery(self.good_files()))
        self.assertEqual(self.app.state(self.stored()), "delivered")
        self.assertEqual(len(self.stored()["deliveries"]), 2)

    def test_the_tool_reopens(self):
        self.close()
        result = tool_result(self.app, {"name": "job_reopen", "arguments": {"job": self.job}})
        self.assertFalse(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"])["state"], "open")
        self.assertEqual(TOOL_NAMES["job_reopen"]["inputSchema"]["required"], ["job"])
        again = tool_result(self.app, {"name": "job_reopen", "arguments": {"job": self.job}})
        self.assertTrue(again["isError"])

    def test_closed_reopened_and_paused_again_keeps_the_first_close(self):
        self.close(reason="first")
        first = self.stored()["closed"]
        self.app.reopen(self.job)
        self.close(reason="second")
        stored = self.stored()
        self.assertEqual(stored["closed"]["reason"], "second")
        self.assertEqual([r["reason"] for r in stored["reopened"]], ["first"])
        self.assertEqual(stored["reopened"][0]["closed"], first["closed"])
        self.assertEqual([j["id"] for j in self.app.resume()["jobs"]], [self.job])
        self.app.reopen(self.job)
        self.assertEqual([r["reason"] for r in self.stored()["reopened"]], ["first", "second"])


class PausedResumeTests(PauseCase):
    def test_a_paused_job_is_listed_with_its_reopen_step(self):
        self.close(reason="r" * 400)
        listed = self.app.resume()["jobs"]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["state"], "closed")
        why = "paused: " + "r" * 297 + "..."
        self.assertEqual(listed[0]["next"], {"tool": "job_reopen", "who": "poster", "why": why})

    def test_a_job_closed_without_pause_stays_finished(self):
        self.close(paused=False)
        self.assertEqual(self.app.resume()["jobs"], [])
        self.assertEqual(self.app.resume(self.job)["next"],
                         {"tool": None, "who": None, "why": "the job is closed: later"})

    def test_a_paused_job_alone_gives_the_same_step(self):
        self.close(reason="away")
        answer = self.app.resume(self.job)
        self.assertEqual(answer["next"], {"tool": "job_reopen", "who": "poster", "why": "paused: away"})
        self.assertEqual(answer["state"], "closed")
        self.assertEqual(answer["closed_reason"], "away")
        self.assertEqual(self.app.resume()["jobs"][0]["next"], answer["next"])

    def test_the_repo_filter_applies_to_paused_jobs(self):
        self.close()
        self.assertEqual(len(self.app.resume(repo=str(self.repo))["jobs"]), 1)
        self.assertEqual(self.app.resume(repo=str(self.base))["jobs"], [])


if __name__ == "__main__":
    unittest.main()
