import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from lightjob.server import RESUME_LIMIT, RESUME_LIMIT_MAX, TOOL_NAMES, prune_text, resume_answer, tool_result
from lightjob.store import write_atomic

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_drafts_pause import DraftCase
from test_fast_prune import Own, own_call


def plant_draft(folder, name, value, raw=None):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    write_atomic(path, raw if raw is not None else json.dumps(value).encode("utf-8"))
    return path


class ResumeAnswerTests(unittest.TestCase):
    def test_schema_and_resume_answer(self):
        self.assertEqual((RESUME_LIMIT, RESUME_LIMIT_MAX), (20, 500))
        self.assertEqual(
            TOOL_NAMES["job_resume"]["inputSchema"]["properties"]["limit"],
            {"type": "integer", "minimum": 1, "maximum": 500,
             "description": "Without job: newest N jobs and drafts to return (default 20)."},
        )
        single = {"job": "1", "state": "open"}
        self.assertIs(resume_answer(single, limit=1), single)
        at_limit = {"jobs": [{"id": "0"}, {"id": "1"}], "drafts": [{"rel": "d0"}, {"rel": "d1"}]}
        self.assertIs(resume_answer(at_limit, limit=2), at_limit)

        raw_default = {"jobs": [{"id": str(i)} for i in range(21)], "drafts": []}
        got = resume_answer(raw_default)
        self.assertEqual([j["id"] for j in got["jobs"]], [str(i) for i in range(1, 21)])
        self.assertEqual((got["total_jobs"], got["more_jobs"], len(raw_default["jobs"])), (21, 1, 21))
        self.assertNotIn("total_drafts", got)
        self.assertNotIn("more_drafts", got)

        drafts_only = {"jobs": [{"id": "1"}], "drafts": [{"rel": f"d{i}"} for i in range(4)]}
        got_d = resume_answer(drafts_only, limit=2)
        self.assertEqual((got_d["jobs"], [d["rel"] for d in got_d["drafts"]]), ([{"id": "1"}], ["d2", "d3"]))
        self.assertEqual((got_d["total_drafts"], got_d["more_drafts"]), (4, 2))
        self.assertNotIn("total_jobs", got_d)
        self.assertNotIn("more_jobs", got_d)

        both = {"jobs": [{"id": str(i)} for i in range(5)], "drafts": [{"rel": f"d{i}"} for i in range(4)]}
        got_b = resume_answer(both, limit=2)
        self.assertEqual(([j["id"] for j in got_b["jobs"]], got_b["total_jobs"], got_b["more_jobs"]), (["3", "4"], 5, 3))
        self.assertEqual(([d["rel"] for d in got_b["drafts"]], got_b["total_drafts"], got_b["more_drafts"]), (["d2", "d3"], 4, 2))
        self.assertEqual((len(both["jobs"]), len(both["drafts"])), (5, 4))


class ResumeToolLimitTests(DraftCase):
    def add_job(self, job_id, repo):
        job = self.app.store.load_job(self.job)
        (self.base / "state" / "jobs" / str(job_id)).mkdir()
        self.app.store.save_job({**job, "id": str(job_id), "repo": str(repo), "title": f"job {job_id}"})

    def test_limit_validation_default_and_repo_filter(self):
        for bad in (0, -1, 501, True, False, "5", 1.5):
            with self.subTest(limit=bad):
                res = tool_result(self.app, {"name": "job_resume", "arguments": {"limit": bad}})
                self.assertTrue(res["isError"])
                self.assertEqual(res["content"][0]["text"], f"limit must be an integer from 1 to {RESUME_LIMIT_MAX}, got {bad!r}")
        combined = tool_result(self.app, {"name": "job_resume", "arguments": {"job": self.job, "limit": 5}})
        self.assertTrue(combined["isError"])
        self.assertEqual(combined["content"][0]["text"], "limit cannot be combined with job")
        for ok in (1, 500):
            self.assertFalse(tool_result(self.app, {"name": "job_resume", "arguments": {"limit": ok}})["isError"])

        other = self.base / "other"
        other.mkdir()
        for i in range(2, 23):
            self.add_job(i, self.repo if i <= 18 else other)
        for i in range(21):
            repo = self.repo if i < 18 else other
            plant_draft(self.drafts_dir(), f"d{i:02d}.json", self.draft(repo, f"s{i:02d}.md", f"2030-01-01T00:00:{i:02d}Z"))

        default_res = tool_result(self.app, {"name": "job_resume", "arguments": {}})
        self.assertFalse(default_res["isError"])
        d = json.loads(default_res["content"][0]["text"])
        self.assertEqual((len(d["jobs"]), d["total_jobs"], d["more_jobs"]), (20, 22, 2))
        self.assertEqual((len(d["drafts"]), d["total_drafts"], d["more_drafts"]), (20, 21, 1))

        repo_res = tool_result(self.app, {"name": "job_resume", "arguments": {"repo": str(other), "limit": 2}})
        self.assertFalse(repo_res["isError"])
        r = json.loads(repo_res["content"][0]["text"])
        self.assertEqual(([j["id"] for j in r["jobs"]], r["total_jobs"], r["more_jobs"]), (["21", "22"], 4, 2))
        self.assertEqual(([x["rel"] for x in r["drafts"]], r["total_drafts"], r["more_drafts"]), (["s19.md", "s20.md"], 3, 1))


class PruneDraftsTests(DraftCase):
    def test_missing_dir_existing_corrupt_and_incomplete_drafts(self):
        self.assertNotIn("drafts", self.app.prune())
        self.assertFalse(self.drafts_dir().exists())
        self.lint()
        self.assertNotIn("drafts", self.app.prune())
        self.assertEqual(len(self.draft_files()), 1)

        kept = [
            plant_draft(self.drafts_dir(), "01-corrupt.json", None, raw=b"{broken"),
            plant_draft(self.drafts_dir(), "02-list.json", [1, 2]),
            plant_draft(self.drafts_dir(), "03-norel.json", {"repo": str(self.repo)}),
            plant_draft(self.drafts_dir(), "04-norepo.json", {"rel": "missing.md"}),
            plant_draft(self.drafts_dir(), "05-keep.txt", self.draft(self.repo, "missing.md", "2030Z")),
        ]
        res = self.app.prune()
        self.assertNotIn("drafts", res)
        self.assertEqual(res["errors"], [])
        self.assertTrue(all(p.is_file() for p in kept))

    def test_dry_run_real_prune_oserror_and_budget_stop(self):
        self.lint()
        m1 = plant_draft(self.drafts_dir(), "a-missing.json", self.draft(self.repo, "gone1.md", "2030Z"))
        m2 = plant_draft(self.drafts_dir(), "b-missing.json", self.draft(self.repo, "gone2.md", "2030Z"))
        self.assertEqual(self.app.prune(dry_run=True)["drafts"], 2)
        self.assertTrue(m1.is_file() and m2.is_file())

        real_unlink = Path.unlink

        def flaky(path_self, *args, **kwargs):
            if path_self == m1:
                raise OSError("busy")
            return real_unlink(path_self, *args, **kwargs)

        with mock.patch.object(Path, "unlink", own_call(real_unlink, flaky)):
            partial = self.app.prune()
        self.assertEqual(partial["drafts"], 1)
        self.assertEqual(partial["errors"], [{"job": "draft", "path": str(m1), "error": "busy"}])
        self.assertTrue(m1.is_file() and not m2.exists())

        with mock.patch.object(Path, "unlink", own_call(Path.unlink, mock.Mock(side_effect=OSError("locked")))):
            failed_only = self.app.prune()
        self.assertNotIn("drafts", failed_only)
        self.assertEqual(failed_only["errors"], [{"job": "draft", "path": str(m1), "error": "locked"}])

        self.app.close(self.job, "done")
        work = self.app.store.job_dir(self.job) / "work" / "1"
        work.mkdir(parents=True)
        (work / "a.bin").write_bytes(b"abc")
        ticks = iter([0.0])
        with mock.patch("lightjob.jobs.time", Own(time, monotonic=lambda: next(ticks, 5.0))):
            stopped = self.app.prune(budget=1.0)
        self.assertEqual((stopped["stopped"], stopped["remaining"]), (True, 1))
        self.assertNotIn("drafts", stopped)
        self.assertTrue(m1.is_file())

        real = self.app.prune()
        self.assertEqual((real["drafts"], real["dirs"]), (1, 1))
        self.assertTrue(not m1.exists() and self.own_path().is_file())
        self.assertNotIn("drafts", self.app.prune())

    def test_prune_text_formatting(self):
        root = self.app.store.root
        self.assertEqual(prune_text(self.app), (f"lightjob: nothing to prune (state {root}).\n", False))

        m1 = plant_draft(self.drafts_dir(), "a.json", self.draft(self.repo, "gone1.md", "2030Z"))
        plant_draft(self.drafts_dir(), "b.json", self.draft(self.repo, "gone2.md", "2030Z"))
        self.assertEqual(prune_text(self.app, dry_run=True),
                         (f"lightjob: would prune 0 dir(s) across 0 job(s), 0 bytes, 2 missing draft(s) (state {root}).\n", False))
        self.assertEqual(prune_text(self.app, dry_run=False),
                         (f"lightjob: pruned 0 dir(s) across 0 job(s), 0 bytes, 2 missing draft(s) (state {root}).\n", False))

        self.app.close(self.job, "done")
        work = self.app.store.job_dir(self.job) / "work"
        work.mkdir()
        (work / "b.bin").write_bytes(b"12345")
        self.assertEqual(prune_text(self.app, dry_run=True),
                         (f"lightjob: would prune 1 dir(s) across 1 job(s), 5 bytes (state {root}).\n", False))
        plant_draft(self.drafts_dir(), "a.json", self.draft(self.repo, "gone1.md", "2030Z"))
        self.assertEqual(prune_text(self.app, dry_run=False),
                         (f"lightjob: pruned 1 dir(s) across 1 job(s), 5 bytes, 1 missing draft(s) (state {root}).\n", False))
        plant_draft(self.drafts_dir(), "a.json", self.draft(self.repo, "gone1.md", "2030Z"))
        with mock.patch.object(Path, "unlink", own_call(Path.unlink, mock.Mock(side_effect=OSError("locked")))):
            self.assertEqual(prune_text(self.app, dry_run=False),
                             (f"lightjob: pruned 0 dir(s) across 0 job(s), 0 bytes (state {root}).\nerror draft {m1}: locked\n", True))
