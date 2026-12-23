import subprocess
import sys
import unittest
from pathlib import Path

from lightjob.judge import fresh_clone
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_deliver_clone import CloneCase
from test_lightjob import GATE_ANSWER, JobCase, git, head_of
from test_merge import EXIT_3, MOVE, STAGE, STEP, MergeCase, git_path, write_hook

ANSWER_0 = b"def answer():\n    return 0\n"
ANSWER_42 = b"def answer():\n    return 42\n"
BATCH = b"@echo off\r\nexit /b 0\r\n"
LINES = b"".join(b"line %d\r\n" % n for n in range(1, 11))
EDITED = LINES.replace(b"line 2\r", b"line two\r")


def commit(repo, files):
    for rel, data in files.items():
        (repo / rel).write_bytes(data)
    git(["add", "-A"], repo)
    git(["commit", "--quiet", "-m", "work"], repo)
    return git(["rev-parse", "HEAD"], repo)


class BytesCase(CloneCase):
    gate_lines = [GATE_ANSWER, "mutants: off"]

    def setUp(self):
        super().setUp()
        for key, value in (("core.autocrlf", "false"), ("user.name", "Repo Owner"),
                           ("user.email", "owner@example.invalid")):
            git(["config", key, value], self.repo)
        self.commit = commit(self.repo, {"src/app.py": ANSWER_0, "src/lines.txt": LINES})
        self.job = self.app.post("docs/spec.md", str(self.repo), self.commit, 10, "bytes")["id"]
        fresh_clone(str(self.repo), self.commit, self.base / "mine")

    def paid(self, *rounds):
        for files in rounds:
            commit(self.worker(), files)
        self.full_gate()
        self.send()
        report = self.app.judge(self.job)
        self.assertTrue(report["passed"], report["checks"])
        self.app.verdict(self.job, True, "", [])
        self.app.pay(self.job)
        return Path(report["clone"]["path"])

    def pull(self, rev):
        git(["fetch", "--quiet", str(self.worker()), "HEAD"], self.repo)
        git(["merge", "--quiet", "--ff-only", rev], self.repo)
        return head_of(self.repo)

    def tree(self, repo):
        return git(["rev-parse", "HEAD^{tree}"], repo)

    def listed(self):
        return [row["id"] for row in self.app.resume()["jobs"]]


class ExactBytesTests(BytesCase):
    def test_r1_judge_and_three_way_merge_keep_carriage_returns(self):
        judged = self.paid({"src/app.py": ANSWER_42, "src/lines.txt": EDITED, "src/new.bat": BATCH})
        self.assertEqual(self.tree(judged), self.tree(self.worker()))
        moved = commit(self.repo, {"src/lines.txt": LINES.replace(b"line 5\r", b"line five\r")})
        patch = next(Path(self.app.store.load_job(self.job)["deliveries"][0]["files"]).glob("patches/*.patch"))
        plain = subprocess.run(["git", "apply", "--check", str(patch)], cwd=self.repo, stdin=subprocess.DEVNULL,
                               capture_output=True)
        self.assertNotEqual(plain.returncode, 0)
        result = self.app.merge(self.job)
        self.assertTrue(result["merged"], result)
        self.assertEqual(git(["rev-parse", "HEAD^"], self.repo), moved)
        self.assertEqual((self.repo / "src" / "lines.txt").read_bytes(), EDITED.replace(b"line 5\r", b"line five\r"))
        self.assertEqual((self.repo / "src" / "new.bat").read_bytes(), BATCH)

    def test_e1_an_edit_of_a_committed_crlf_file_is_judged_byte_for_byte(self):
        commit(self.worker(), {"src/app.py": ANSWER_42, "src/lines.txt": EDITED})
        self.full_gate()
        self.send()
        report = self.app.judge(self.job)
        self.assertTrue(report["checks"]["apply"]["passed"], report["checks"]["apply"])
        judged = Path(report["clone"]["path"]) / "src" / "lines.txt"
        self.assertEqual(judged.read_bytes(), EDITED)
        self.assertEqual(judged.read_bytes(), (self.worker() / "src" / "lines.txt").read_bytes())

    def test_e2_a_new_crlf_file_is_judged_and_merged_with_its_line_ends(self):
        judged = self.paid({"src/app.py": ANSWER_42, "src/new.bat": BATCH})
        self.assertEqual((judged / "src" / "new.bat").read_bytes(), BATCH)
        result = self.app.merge(self.job)
        self.assertTrue(result["merged"], result)
        self.assertNotIn("already_applied", result)
        self.assertEqual((self.repo / "src" / "new.bat").read_bytes(), BATCH)
        self.assertEqual(self.tree(self.repo), self.tree(self.worker()))

    def test_e3_a_paid_job_pulled_by_hand_merges_and_leaves_the_resume_list(self):
        self.paid({"src/new.bat": BATCH}, {"src/app.py": ANSWER_42})
        pulled = self.pull("FETCH_HEAD")
        self.assertEqual(pulled, git(["rev-parse", "HEAD"], self.worker()))
        self.assertIn(self.job, self.listed())
        result = self.app.merge(self.job)
        self.assertIs(result["merged"], True, result)
        self.assertIs(result["already_applied"], True)
        self.assertEqual(head_of(self.repo), pulled)
        self.assertNotIn(self.job, self.listed())
        self.assertIs(self.app.status(self.job)["merges"][0]["already_applied"], True)

    def test_e4_a_delivery_of_which_head_holds_the_first_patch_merges_the_second(self):
        self.paid({"src/new.bat": BATCH}, {"src/app.py": ANSWER_42})
        first = self.pull("FETCH_HEAD~1")
        self.assertEqual((self.repo / "src" / "app.py").read_bytes(), ANSWER_0)
        result = self.app.merge(self.job)
        self.assertTrue(result["merged"], result)
        self.assertNotIn("already_applied", result)
        self.assertEqual(result["base"], first)
        self.assertEqual(result["head"], head_of(self.repo))
        self.assertEqual(git(["rev-parse", "HEAD^"], self.repo), first)
        self.assertEqual(self.tree(self.repo), self.tree(self.worker()))


class WarmNestedTests(JobCase):
    gate_lines = ["warm: true", "keep: target/", GATE_ANSWER, "mutants: off"]

    def test_r2_a_nested_repository_does_not_survive_into_the_next_judging(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        clone = Path(self.app.judge(self.job)["clone"]["path"])
        for name in ("nested", "target"):
            (clone / name).mkdir()
            git(["init", "--quiet"], clone / name)
            commit(clone / name, {"file.txt": b"left over\n"})
        self.app.deliver(self.job, self.delivery(self.good_files()))
        second = self.app.judge(self.job)
        self.assertTrue(second["passed"], second["checks"])
        self.assertTrue(second["clone"]["reused"])
        self.assertEqual(second["clone"]["reset"][2], {"command": "git clean -ffdx --quiet -e target/", "exit_code": 0})
        self.assertFalse((clone / "nested").exists())
        self.assertTrue((clone / "target" / "file.txt").is_file())


class AlreadyAppliedTests(MergeCase):
    def setUp(self):
        super().setUp()
        patches = Path(self.job_json()["deliveries"][0]["files"]) / "patches"
        git(["am", "--quiet", *[str(p) for p in sorted(patches.iterdir())]], self.repo)
        write_hook(self.repo, "applypatch-msg", "echo call >> .git/calls\n")
        self.before = self.state()

    def assert_no_am(self):
        self.assertFalse(git_path(self.repo, "calls").exists())
        self.assertFalse(git_path(self.repo, "rebase-apply").exists())

    def test_r3_head_that_holds_the_work_is_tested_and_recorded_without_an_am(self):
        git(["config", "user.name", ""], self.repo)
        (self.repo / "README.md").write_text("local edit\n", encoding="utf-8")
        before = self.state()
        result = self.app.merge(self.job)
        self.assertIs(result["merged"], True, result)
        self.assertIs(result["already_applied"], True)
        self.assertIsNone(result["failed"])
        self.assertEqual(result["head"], before[1])
        self.assertEqual(result["base"], before[1])
        self.assertEqual([(c["command"], c["exit_code"]) for c in result["commands"]], [(STEP, 0)])
        self.assertEqual(result["untested_local_changes"], ["README.md"])
        self.assertEqual(self.state(), before)
        self.assert_no_am()

    def test_r3_a_head_that_moved_while_testing_is_not_recorded_as_merged(self):
        self.step(MOVE)
        result = self.app.merge(self.job)
        moved = head_of(self.repo)
        self.assertNotEqual(moved, self.before[1])
        self.assertIs(result["merged"], False)
        self.assertNotIn("already_applied", result)
        self.assertEqual(result["head"], moved)
        self.assertEqual(result["failed"], f"HEAD of {self.repo.resolve()} moved from {self.before[1]} to {moved} "
                                           "while the merge commands ran")
        self.assert_no_am()

    def test_r3_a_change_staged_while_testing_is_refused(self):
        self.step(STAGE)
        result = self.app.merge(self.job)
        self.assertIs(result["merged"], False)
        self.assertNotIn("already_applied", result)
        self.assertTrue(result["failed"].endswith("differs from HEAD; commit or unstage those changes first"))
        self.assert_no_am()

    def test_r4_a_failing_merge_command_is_reported_like_any_other(self):
        self.step(EXIT_3)
        result = self.app.merge(self.job)
        self.assert_untouched(self.before, result)
        self.assertNotIn("already_applied", result)
        self.assertEqual(result["failed"], f"merge command 1 exited 3: {STEP}")
        self.assertEqual([c["exit_code"] for c in result["commands"]], [3])
        self.assert_no_am()


if __name__ == "__main__":
    unittest.main()
