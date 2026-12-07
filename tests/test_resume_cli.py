import io
import json
import os
import subprocess
import sys
import time
import types
import unittest
from pathlib import Path

from lightjob import server
from lightjob.jobs import cut
from lightjob.server import clear_hint, resume_text, tool_result
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge
from test_lightjob import GATE_ANSWER, ROOT, load_tests
from test_resume import ResumeCase

SPEC = "docs/spec.md"
SAFE = "Safe to clear: this job's state is saved. After /clear, resume with job_resume {}."
AFTER_MERGE = "Safe to clear after job_merge {0}; resume with job_resume {0}."


def row(n, title="t", state="open", tool="job_brief", who="worker", why="read", missing=False):
    entry = {"id": str(n), "title": title, "state": state, "repo": "r",
             "next": {"tool": tool, "who": who, "why": why}, "notes": 0}
    if missing:
        entry["clone_missing"] = True
    return entry


def draft(rel="docs/a.md", repo="/r", linted="2030-01-01", warnings=2, missing=False):
    entry = {"repo": repo, "rel": rel, "commit": "c", "linted": linted, "warnings": warnings}
    if missing:
        entry["missing"] = True
    return entry


def stub(jobs, drafts, root="/state"):
    asked = []

    def resume(job_id=None, repo=None):
        asked.append(repo)
        return {"jobs": jobs, "drafts": drafts}

    return types.SimpleNamespace(resume=resume, store=types.SimpleNamespace(root=Path(root))), asked


def call(app, name, **arguments):
    return tool_result(app, {"name": name, "arguments": arguments})


class TextTests(unittest.TestCase):
    def test_nothing_to_resume_gives_the_empty_text(self):
        app, asked = stub([], [])
        self.assertEqual(resume_text(app, None), "")
        self.assertEqual(asked, [None])

    def test_the_repo_is_passed_on(self):
        app, asked = stub([], [])
        resume_text(app, "/some/repo")
        self.assertEqual(asked, ["/some/repo"])

    def test_jobs_then_drafts(self):
        app, _ = stub([row(3, "Title", "delivered", "job_judge", "poster", "judge it"),
                       row(5, "Other", "paid", None, None, "done", missing=True)],
                      [draft(), draft("docs/b.md", "/q", "2031", 0, missing=True)], "/state")
        head = f"lightjob: 2 unfinished jobs, 2 drafts (state {Path('/state')}). Resume one with job_resume <id>."
        self.assertEqual(resume_text(app, None), "\n".join([
            head,
            "job 3 [delivered] Title -> job_judge (poster): judge it",
            "job 5 [paid] Other -> nothing (-): done CLONE MISSING",
            "draft docs/a.md in /r (linted 2030-01-01, 2 warnings, not posted)",
            "draft docs/b.md in /q (linted 2031, 0 warnings, not posted) MISSING",
        ]) + "\n")

    def test_a_drafts_only_text(self):
        app, _ = stub([], [draft()])
        lines = resume_text(app, None).splitlines()
        self.assertEqual(lines[0], f"lightjob: 0 unfinished jobs, 1 drafts (state {Path('/state')}). "
                                   "Resume one with job_resume <id>.")
        self.assertEqual(len(lines), 2)

    def test_titles_cut_at_60_and_reasons_at_100(self):
        title = "T" * 61
        why = "w" * 101
        app, _ = stub([row(1, title, why=why), row(2, "T" * 60, why="w" * 100)], [])
        lines = resume_text(app, None).splitlines()
        self.assertEqual(lines[1], f"job 1 [open] {cut(title, 60)} -> job_brief (worker): {cut(why, 100)}")
        self.assertEqual(cut(title, 60), "T" * 57 + "...")
        self.assertEqual(lines[2], f"job 2 [open] {'T' * 60} -> job_brief (worker): {'w' * 100}")

    def test_twenty_jobs_print_fifteen_lines_and_a_more_line(self):
        app, _ = stub([row(i) for i in range(1, 21)], [])
        lines = resume_text(app, None).splitlines()
        self.assertEqual(len(lines), 17)
        self.assertIn("20 unfinished jobs, 0 drafts", lines[0])
        self.assertEqual(lines[1], "job 1 [open] t -> job_brief (worker): read")
        self.assertEqual(lines[15], "job 15 [open] t -> job_brief (worker): read")
        self.assertEqual(lines[16], "... and 5 more: call job_resume")

    def test_jobs_come_before_drafts_in_the_cap(self):
        app, _ = stub([row(i) for i in range(1, 14)], [draft(f"d{i}.md") for i in range(4)])
        lines = resume_text(app, None).splitlines()
        self.assertEqual(len(lines), 17)
        self.assertEqual(lines[13], "job 13 [open] t -> job_brief (worker): read")
        self.assertEqual(lines[14], "draft d0.md in /r (linted 2030-01-01, 2 warnings, not posted)")
        self.assertEqual(lines[15], "draft d1.md in /r (linted 2030-01-01, 2 warnings, not posted)")
        self.assertEqual(lines[16], "... and 2 more: call job_resume")

    def test_exactly_fifteen_lines_have_no_more_line(self):
        app, _ = stub([row(i) for i in range(1, 16)], [])
        lines = resume_text(app, None).splitlines()
        self.assertEqual(len(lines), 16)
        self.assertNotIn("more", lines[-1])


class StateCase(ResumeCase):
    def run_main(self, argv, encoding="utf-8"):
        out = io.TextIOWrapper(io.BytesIO(), encoding=encoding, newline="")
        err = io.StringIO()
        server.main(argv, stdout=out, stderr=err)
        out.flush()
        return out.buffer.getvalue().decode(encoding), err.getvalue()

    def state_args(self):
        return ["--dir", str(self.base / "state")]

    def files(self):
        return sorted(p.relative_to(self.base).as_posix() for p in self.base.rglob("*"))

    def set_title(self, title):
        job = self.app.store.load_job(self.job)
        self.app.store.save_job({**job, "title": title})


class MainTests(StateCase):
    def test_the_text_goes_to_stdout_and_nothing_to_stderr(self):
        out, err = self.run_main([*self.state_args(), "--resume"])
        self.assertEqual(err, "")
        self.assertEqual(out, resume_text(self.app, None))
        self.assertTrue(out.startswith("lightjob: 1 unfinished jobs, 0 drafts (state "))
        self.assertIn(f"job {self.job} [open] answer -> job_brief (worker): ", out)

    def test_nothing_is_written(self):
        before = self.files()
        stamps = {p: p.stat().st_mtime_ns for p in self.base.rglob("*") if p.is_file()}
        self.run_main([*self.state_args(), "--resume"])
        self.assertEqual(self.files(), before)
        self.assertEqual({p: p.stat().st_mtime_ns for p in self.base.rglob("*") if p.is_file()}, stamps)

    def test_repo_filters(self):
        other = self.base / "elsewhere"
        other.mkdir()
        out, err = self.run_main([*self.state_args(), "--resume", "--repo", str(other)])
        self.assertEqual((out, err), ("", ""))
        out, _ = self.run_main([*self.state_args(), "--resume", "--repo", str(self.repo)])
        self.assertIn(f"job {self.job} [open]", out)

    def test_a_cp1252_console_gets_replacement_characters(self):
        self.set_title("café 中文")
        out, err = self.run_main([*self.state_args(), "--resume"], encoding="cp1252")
        self.assertEqual(err, "")
        self.assertIn("café ??", out)

    def test_the_parser_refuses_bad_combinations(self):
        for argv in (["--repo", "x"], ["--resume", "--judge-one", "1", "1"]):
            with self.subTest(argv=argv):
                err = io.StringIO()
                with self.assertRaises(SystemExit) as raised:
                    server.main([*self.state_args(), *argv], stdout=io.StringIO(), stderr=err)
                self.assertEqual(raised.exception.code, 2)

    def test_a_missing_state_directory_prints_nothing_and_is_not_created(self):
        missing = self.base / "nope"
        out, err = self.run_main(["--dir", str(missing), "--resume"])
        self.assertEqual((out, err), ("", ""))
        self.assertFalse(missing.exists())

    def test_a_broken_job_json_prints_nothing(self):
        (self.base / "state" / "jobs" / self.job / "job.json").write_text("not json", encoding="utf-8")
        self.assertEqual(self.run_main([*self.state_args(), "--resume"]), ("", ""))

    def test_one_broken_job_empties_the_whole_text(self):
        job = self.app.store.load_job(self.job)
        self.app.store.save_job({**job, "id": "2"})
        self.assertIn("2 unfinished jobs", self.run_main([*self.state_args(), "--resume"])[0])
        (self.base / "state" / "jobs" / "2" / "job.json").write_text("{", encoding="utf-8")
        self.assertEqual(self.run_main([*self.state_args(), "--resume"]), ("", ""))

    def test_a_state_path_that_is_a_file_prints_nothing(self):
        path = self.base / "afile"
        path.write_text("x", encoding="utf-8")
        self.assertEqual(self.run_main(["--dir", str(path), "--resume"]), ("", ""))
        self.assertEqual(path.read_text(encoding="utf-8"), "x")

    def test_a_failing_stream_prints_nothing_and_does_not_raise(self):
        class Broken:
            encoding = "utf-8"

            def write(self, text):
                raise OSError("closed")

            def flush(self):
                raise OSError("closed")

        server.main([*self.state_args(), "--resume"], stdout=Broken(), stderr=io.StringIO())

    def test_a_hundred_jobs_resume_within_ten_seconds(self):
        job = self.app.store.load_job(self.job)
        for i in range(2, 101):
            self.app.store.save_job({**job, "id": str(i)})
        started = time.monotonic()
        text = resume_text(self.app, None)
        self.assertLess(time.monotonic() - started, 10)
        self.assertIn("100 unfinished jobs", text)
        self.assertEqual(len(text.splitlines()), 17)


class SubprocessTests(StateCase):
    def run_cli(self, args):
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        env.pop("LIGHTJOB_DIR", None)
        return subprocess.run([sys.executable, "-m", "lightjob", *args], cwd=ROOT, env=env, input=b"",
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)

    def test_the_real_command(self):
        proc = self.run_cli([*self.state_args(), "--resume"])
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stderr, b"")
        self.assertEqual(proc.stdout.decode("utf-8").replace("\r\n", "\n"), resume_text(self.app, None))

    def test_a_broken_state_prints_nothing(self):
        (self.base / "state" / "jobs" / self.job / "job.json").write_text("not json", encoding="utf-8")
        proc = self.run_cli([*self.state_args(), "--resume"])
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, b"", b""))

    def test_a_missing_directory_is_not_created(self):
        missing = self.base / "nope"
        proc = self.run_cli(["--dir", str(missing), "--resume"])
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, b"", b""))
        self.assertFalse(missing.exists())

    def test_repo_alone_is_refused(self):
        proc = self.run_cli([*self.state_args(), "--repo", "x"])
        self.assertEqual(proc.returncode, 2)


class HintTests(ResumeCase):
    def second(self, answer):
        self.assertFalse(answer["isError"], answer)
        return answer["content"][1:]

    def test_post_adds_the_hint(self):
        answer = call(self.app, "job_post", spec=SPEC, repo=str(self.repo), commit=self.commit, bounty=5,
                      title="again")
        job = json.loads(answer["content"][0]["text"])["id"]
        self.assertEqual(self.second(answer), [{"type": "text", "text": SAFE.format(job)}])
        self.assertEqual(len(answer["content"]), 2)

    def test_close_adds_the_hint(self):
        answer = call(self.app, "job_close", job=self.job, reason="done")
        self.assertEqual(self.second(answer), [{"type": "text", "text": SAFE.format(self.job)}])

    def test_a_refusal_has_no_hint(self):
        for name, args in (("job_pay", {"job": self.job}), ("job_close", {"job": "99", "reason": "x"}),
                           ("job_merge", {"job": self.job}), ("job_post", {"spec": SPEC})):
            with self.subTest(name=name):
                answer = call(self.app, name, **args)
                self.assertTrue(answer["isError"])
                self.assertEqual(len(answer["content"]), 1)

    def test_other_answers_have_no_hint(self):
        for name in ("job_status", "job_resume", "job_note"):
            with self.subTest(name=name):
                args = {"job": self.job, "text": "n"} if name == "job_note" else {"job": self.job}
                answer = call(self.app, name, **args)
                self.assertFalse(answer["isError"], answer)
                self.assertEqual(len(answer["content"]), 1)

    def test_the_hint_reads_the_job_of_the_answer(self):
        self.assertEqual(clear_hint(self.app, "job_close", "7"), SAFE.format("7"))


class PaidCase(test_merge.MergeCase):
    def test_pay_with_a_merge_due_names_the_merge(self):
        answer = call(self.app, "job_pay", job=self.job)
        self.assertFalse(answer["isError"], answer)
        self.assertEqual(json.loads(answer["content"][0]["text"])["job"], self.job)
        self.assertTrue(self.app.store.load_job(self.job)["merge_due"])
        self.assertEqual(answer["content"][1:], [{"type": "text", "text": AFTER_MERGE.format(self.job)}])
        self.assertEqual(len(answer["content"]), 2)

    def test_a_merged_answer_has_the_hint_and_pay_after_it_does_not_wait(self):
        merged = call(self.app, "job_merge", job=self.job)
        self.assertFalse(merged["isError"], merged)
        self.assertTrue(json.loads(merged["content"][0]["text"])["merged"])
        self.assertEqual(merged["content"][1:], [{"type": "text", "text": SAFE.format(self.job)}])
        self.assertEqual(len(merged["content"]), 2)
        paid = call(self.app, "job_pay", job=self.job)
        self.assertFalse(self.app.store.load_job(self.job)["merge_due"])
        self.assertEqual(paid["content"][1:], [{"type": "text", "text": SAFE.format(self.job)}])

    def test_a_failed_merge_has_no_hint(self):
        self.step(test_merge.EXIT_3)
        answer = call(self.app, "job_merge", job=self.job)
        self.assertFalse(answer["isError"], answer)
        self.assertFalse(json.loads(answer["content"][0]["text"])["merged"])
        self.assertEqual(len(answer["content"]), 1)


if __name__ == "__main__":
    unittest.main()
