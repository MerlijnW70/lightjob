import json
import os
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path

from lightjob import judge
from lightjob.server import tool_result
from lightjob.store import LightjobError, read_json
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import GATE_ANSWER, git, load_tests
from test_resume import ResumeCase, snapshot

PASS = "python -c \"pass\""
NOTES = "# Notes\n\nBuilt answer().\n\n## Deviations\n\nnone\n"
GOOD = {"src/app.py": "def answer():\n    return 42\n"}
KEYS = ["dirty", "exists", "path", "temporary", "undelivered", "warnings"]


def remove(path):
    def force(function, target, error):
        os.chmod(target, stat.S_IWRITE)
        function(target)

    shutil.rmtree(path, onexc=force) if sys.version_info >= (3, 12) else shutil.rmtree(path, onerror=force)


class CloneCase(ResumeCase):
    gate_lines = [GATE_ANSWER, "fast: " + PASS, "mutants: off"]

    def setUp(self):
        super().setUp()
        self.app.temp_root = str(self.base)
        self.counter = 0

    def worker(self, name="mine"):
        path = self.base / name
        if not path.exists():
            git(["clone", "--quiet", str(self.repo), str(path)], self.base)
        return path

    def work(self, name="mine", count=1):
        worker = self.worker(name)
        for _ in range(count):
            self.counter += 1
            (worker / "src" / "app.py").write_text(f"def answer():\n    return {40 + self.counter}\n", encoding="utf-8")
            git(["commit", "--quiet", "-am", "work"], worker)
        return git(["rev-parse", "HEAD"], worker)

    def record_path(self):
        return self.app.store.job_dir(self.job) / "clone.json"

    def record(self):
        return read_json(self.record_path())

    def outside(self):
        folder = Path(tempfile.mkdtemp(dir=self.base)) / "sibling"
        folder.mkdir()
        self.app.temp_root = str(folder)

    def clone_of(self):
        return self.resumed()["clone"]

    def send(self, name="mine"):
        self.app.gate(self.job, str(self.worker(name)), full=True)
        return self.app.deliver(self.job, clone=str(self.worker(name)), notes=NOTES)


class RecordTests(CloneCase):
    def test_a_fast_gate_records_the_clone_and_its_head(self):
        head = self.work()
        self.assertFalse(self.record_path().exists())
        answer = self.app.gate(self.job, str(self.worker()))
        self.assertEqual(sorted(answer), ["commands", "gate"])
        self.assertEqual(answer["gate"], "fast")
        record = self.record()
        self.assertEqual(sorted(record), ["head", "path", "recorded"])
        self.assertEqual(record["path"], str(self.worker().resolve()))
        self.assertEqual(record["head"], head)
        self.assertRegex(record["recorded"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")

    def test_a_fast_gate_records_a_null_head_when_git_fails(self):
        self.work()
        worker = self.worker()
        self.app.gate(self.job, str(worker))
        self.assertIsNotNone(self.record()["head"])
        self.app._record_clone(self.job, worker, judge.git_probe(["rev-parse", "nonsense"], worker))
        self.assertIsNone(self.record()["head"])

    def test_the_newest_write_wins(self):
        first = self.work()
        self.app.gate(self.job, str(self.worker()))
        second = self.work()
        self.app.gate(self.job, str(self.worker()))
        self.assertNotEqual(first, second)
        self.assertEqual(self.record()["head"], second)

    def test_a_full_gate_records_the_clone_and_its_head(self):
        head = self.work()
        answer = self.app.gate(self.job, str(self.worker()), full=True)
        self.assertEqual(sorted(answer), ["commands", "gate"])
        self.assertEqual(answer["gate"], "full")
        record = self.record()
        self.assertEqual(record["path"], str(self.worker().resolve()))
        self.assertEqual(record["head"], head)

    def test_a_delivery_records_the_delivered_head(self):
        self.work()
        self.app.gate(self.job, str(self.worker()))
        self.app.gate(self.job, str(self.worker()), full=True)
        before = self.record()
        time.sleep(1.1)
        answer = self.send()
        head = answer["delivery"]["head"]
        self.assertEqual(sorted(answer), ["delivery", "job"])
        record = self.record()
        self.assertEqual(record["head"], head)
        self.assertEqual(record["path"], before["path"])
        self.assertGreater(record["recorded"], before["recorded"])

    def test_a_refused_gate_writes_nothing(self):
        with self.assertRaises(LightjobError):
            self.app.gate(self.job, str(self.base / "nowhere"))
        with self.assertRaises(LightjobError):
            self.app.gate(self.job, str(self.base), full=True)
        self.app.close(self.job, "stop")
        with self.assertRaises(LightjobError):
            self.app.gate(self.job, str(self.worker()))
        self.assertFalse(self.record_path().exists())

    def test_a_refused_delivery_writes_nothing(self):
        self.work()
        self.app.gate(self.job, str(self.worker()))
        before = self.record_path().read_bytes()
        (self.worker() / "src" / "app.py").write_text("changed\n", encoding="utf-8")
        with self.assertRaises(LightjobError):
            self.app.deliver(self.job, clone=str(self.worker()), notes=NOTES)
        with self.assertRaises(LightjobError):
            self.app.deliver(self.job, clone=str(self.worker()), notes="")
        self.assertEqual(self.record_path().read_bytes(), before)

    def test_a_refused_delivery_in_a_fresh_job_writes_nothing(self):
        with self.assertRaises(LightjobError):
            self.app.deliver(self.job, clone=str(self.worker()), notes=NOTES)
        self.assertFalse(self.record_path().exists())


class ProbeTests(CloneCase):
    def test_git_probe_answers_the_stripped_output(self):
        head = self.work()
        self.assertEqual(judge.git_probe(["rev-parse", "HEAD"], self.worker()), head)

    def test_git_probe_answers_none_for_a_nonzero_exit(self):
        self.assertIsNone(judge.git_probe(["rev-parse", "no-such-ref"], self.worker()))
        self.assertIsNone(judge.git_probe(["no-such-command"], self.worker()))

    def test_git_probe_answers_none_for_a_missing_directory(self):
        self.assertIsNone(judge.git_probe(["rev-parse", "HEAD"], self.base / "nowhere"))

    def test_git_probe_does_not_take_the_optional_locks(self):
        worker = self.worker()
        (worker / "src" / "app.py").write_text("x\n", encoding="utf-8")
        before = (worker / ".git" / "index").stat().st_mtime_ns
        self.assertEqual(judge.git_probe(["status", "--porcelain"], worker), "M src/app.py")
        self.assertEqual((worker / ".git" / "index").stat().st_mtime_ns, before)


class ResumeCloneTests(CloneCase):
    def test_no_record_gives_null(self):
        self.assertIsNone(self.clone_of())

    def test_an_invalid_record_gives_null(self):
        for text in ("{not json", "[]", "{}", "{\"path\": 3}", ""):
            self.record_path().write_text(text, encoding="utf-8")
            self.assertIsNone(self.clone_of(), text)

    def test_a_clean_clone_with_no_commits(self):
        self.worker()
        self.app.gate(self.job, str(self.worker()))
        clone = self.clone_of()
        self.assertEqual(sorted(clone), KEYS)
        self.assertEqual(clone["path"], str(self.worker().resolve()))
        self.assertIs(clone["exists"], True)
        self.assertIs(clone["dirty"], False)
        self.assertEqual(clone["undelivered"], 0)
        self.assertIs(clone["temporary"], True)
        self.assertEqual(clone["warnings"], [f"clone in a temporary folder: {clone['path']}"])

    def test_two_commits_are_undelivered(self):
        self.outside()
        self.work(count=2)
        self.app.gate(self.job, str(self.worker()))
        answer = self.resumed()
        clone = answer["clone"]
        path = clone["path"]
        self.assertEqual(clone["undelivered"], 2)
        self.assertIs(clone["temporary"], False)
        self.assertEqual(clone["warnings"], [f"2 commits not delivered in {path}"])
        self.assertEqual(answer["next"]["why"], "read the brief, work in a clone, run job_gate, then job_deliver; "
                         f"the clone {path} holds 2 undelivered commits: run job_gate with full=true there, "
                         "then job_deliver")

    def test_the_count_starts_at_the_latest_delivered_head(self):
        self.outside()
        self.work(count=2)
        self.send()
        clone = self.clone_of()
        self.assertEqual(clone["undelivered"], 0)
        self.assertEqual(clone["warnings"], [])
        self.work(count=2)
        clone = self.clone_of()
        self.assertEqual(clone["undelivered"], 2)
        self.assertEqual(clone["warnings"], [])
        self.assertEqual(self.next_of()["tool"], "job_judge")
        self.assertEqual(self.next_of()["why"], "delivery 1 has no report yet; judge it")
        self.app.judge(self.job)
        self.app.verdict(self.job, False, "no", [])
        answer = self.resumed()
        self.assertEqual(answer["clone"]["warnings"], [f"2 commits not delivered in {clone['path']}"])
        self.assertEqual(answer["next"]["why"], "round 2 answers the last fail reason; the clone "
                         f"{clone['path']} holds 2 undelivered commits: run job_gate with full=true there, "
                         "then job_deliver")

    def test_a_delivery_without_a_head_counts_from_the_pinned_commit(self):
        self.outside()
        self.work(count=2)
        self.app.gate(self.job, str(self.worker()))
        self.app.deliver(self.job, self.delivery(GOOD))
        self.app.judge(self.job)
        self.app.verdict(self.job, False, "no", [])
        self.assertEqual(self.clone_of()["undelivered"], 2)

    def test_a_dirty_clone(self):
        self.outside()
        self.work()
        self.app.gate(self.job, str(self.worker()))
        self.assertIs(self.clone_of()["dirty"], False)
        (self.worker() / "src" / "app.py").write_text("dirty\n", encoding="utf-8")
        clone = self.clone_of()
        self.assertIs(clone["dirty"], True)
        self.assertEqual(clone["warnings"],
                         [f"uncommitted changes in {clone['path']}", f"1 commits not delivered in {clone['path']}"])

    def test_untracked_files_are_not_dirty(self):
        self.outside()
        self.app.gate(self.job, str(self.worker()))
        (self.worker() / "new.txt").write_text("x\n", encoding="utf-8")
        self.assertIs(self.clone_of()["dirty"], False)

    def test_a_missing_clone(self):
        self.outside()
        self.app.gate(self.job, str(self.worker()))
        path = str(self.worker().resolve())
        remove(path)
        answer = self.resumed()
        self.assertEqual(answer["clone"], {"path": path, "exists": False, "dirty": None, "undelivered": None,
                                           "temporary": False, "warnings": [f"clone missing: {path}"]})
        self.assertEqual(answer["next"]["why"], "read the brief, work in a clone, run job_gate, then job_deliver")

    def test_a_folder_without_git_is_missing(self):
        self.outside()
        folder = self.base / "plain"
        folder.mkdir()
        self.record_path().write_text(json.dumps({"path": str(folder), "head": None, "recorded": "x"}),
                                      encoding="utf-8")
        clone = self.clone_of()
        self.assertIs(clone["exists"], False)
        self.assertIsNone(clone["dirty"])

    def test_a_clone_on_a_vanished_drive_never_raises(self):
        self.outside()
        drive = "Q:\\gone\\clone" if os.name == "nt" else "/nonexistent-root/gone/clone"
        self.record_path().write_text(json.dumps({"path": drive, "head": None, "recorded": "x"}), encoding="utf-8")
        clone = self.clone_of()
        self.assertEqual(clone, {"path": drive, "exists": False, "dirty": None, "undelivered": None,
                                 "temporary": False, "warnings": [f"clone missing: {drive}"]})

    def test_failing_git_gives_nulls(self):
        self.outside()
        folder = self.base / "broken"
        folder.mkdir()
        (folder / ".git").write_text("garbage\n", encoding="utf-8")
        self.record_path().write_text(json.dumps({"path": str(folder), "head": None, "recorded": "x"}),
                                      encoding="utf-8")
        clone = self.clone_of()
        self.assertIs(clone["exists"], True)
        self.assertIsNone(clone["dirty"])
        self.assertIsNone(clone["undelivered"])
        self.assertEqual(clone["warnings"], [])

    def test_temporary_follows_temp_root(self):
        self.app.gate(self.job, str(self.worker()))
        self.assertIs(self.clone_of()["temporary"], True)
        self.outside()
        self.assertIs(self.clone_of()["temporary"], False)
        self.app.temp_root = str(self.worker())
        self.assertIs(self.clone_of()["temporary"], True)
        self.app.temp_root = str(self.worker() / "src")
        self.assertIs(self.clone_of()["temporary"], False)

    def test_the_default_temp_root_is_the_system_one(self):
        self.assertEqual(type(self.app).__init__.__code__.co_names.count("gettempdir"), 1)
        self.assertEqual(self.app.__class__(self.base / "other").temp_root, tempfile.gettempdir())

    def test_the_warnings_come_in_order(self):
        self.work(count=3)
        self.app.gate(self.job, str(self.worker()))
        (self.worker() / "src" / "app.py").write_text("dirty\n", encoding="utf-8")
        path = self.clone_of()["path"]
        self.assertEqual(self.clone_of()["warnings"], [
            f"uncommitted changes in {path}", f"3 commits not delivered in {path}",
            f"clone in a temporary folder: {path}"])
        remove(path)
        self.assertEqual(self.clone_of()["warnings"], [f"clone missing: {path}",
                                                       f"clone in a temporary folder: {path}"])

    def test_a_paid_or_closed_job_shows_the_clone_without_the_temporary_warning(self):
        self.work()
        self.app.gate(self.job, str(self.worker()))
        self.app.close(self.job, "stop")
        clone = self.clone_of()
        self.assertIs(clone["temporary"], True)
        self.assertEqual(sorted(clone), KEYS)
        self.assertNotIn(f"clone in a temporary folder: {clone['path']}", clone["warnings"])

    def test_a_paid_job_shows_the_clone_without_the_temporary_warning(self):
        self.counter = 1
        self.work()
        self.send()
        report = self.app.judge(self.job)
        self.app.verdict(self.job, True, "", self.accept_all(report))
        self.app.pay(self.job)
        clone = self.clone_of()
        self.assertIs(clone["temporary"], True)
        self.assertEqual(clone["warnings"], [])

    def test_a_delivered_job_still_warns_about_the_temporary_folder(self):
        self.work()
        self.send()
        clone = self.clone_of()
        self.assertEqual(clone["warnings"], [f"clone in a temporary folder: {clone['path']}"])


class ListAndNextTests(CloneCase):
    def test_a_listed_job_with_a_missing_clone_is_flagged(self):
        self.app.gate(self.job, str(self.worker()))
        row = self.app.resume()["jobs"][0]
        self.assertNotIn("clone_missing", row)
        remove(self.worker())
        row = self.app.resume()["jobs"][0]
        self.assertIs(row["clone_missing"], True)
        self.assertIs(self.app.resume(repo=str(self.repo))["jobs"][0]["clone_missing"], True)

    def test_a_listed_job_with_an_invalid_record_has_no_flag(self):
        self.record_path().write_text("{broken", encoding="utf-8")
        self.assertNotIn("clone_missing", self.app.resume()["jobs"][0])

    def test_the_list_starts_no_probe(self):
        self.work(count=2)
        self.app.gate(self.job, str(self.worker()))
        row = self.app.resume()["jobs"][0]
        self.assertEqual(row["next"]["why"], "read the brief, work in a clone, run job_gate, then job_deliver")
        self.assertEqual(sorted(row), ["id", "next", "notes", "repo", "state", "title"])

    def test_the_suffix_stays_out_of_next_action_and_brief(self):
        self.work(count=2)
        self.app.gate(self.job, str(self.worker()))
        job = self.app.store.load_job(self.job)
        self.assertEqual(self.app.next_action(job, "open")["why"],
                         "read the brief, work in a clone, run job_gate, then job_deliver")
        self.assertEqual(self.app.resume()["jobs"][0]["next"]["why"],
                         "read the brief, work in a clone, run job_gate, then job_deliver")

    def test_no_suffix_for_zero_commits_or_other_tools(self):
        self.app.gate(self.job, str(self.worker()))
        self.assertEqual(self.next_of()["why"], "read the brief, work in a clone, run job_gate, then job_deliver")
        self.work(count=2)
        self.app.question(self.job, "why?")
        answer = self.resumed()
        self.assertEqual(answer["next"]["tool"], "job_answer")
        self.assertEqual(answer["next"]["why"], f"questions {answer['open_questions'][0]['id']} wait for an answer")


class UntouchedTests(CloneCase):
    def test_resume_leaves_the_clone_untouched(self):
        self.work(count=2)
        worker = self.worker()
        self.app.gate(self.job, str(worker))
        (worker / "src" / "app.py").write_text("dirty\n", encoding="utf-8")
        status = git(["status", "--porcelain"], worker)
        head = git(["rev-parse", "HEAD"], worker)
        index = (worker / ".git" / "index").stat().st_mtime_ns
        files = snapshot(self.base / "state")
        time.sleep(0.05)
        self.resumed()
        tool_result(self.app, {"name": "job_resume", "arguments": {"job": self.job}})
        self.app.resume()
        self.assertEqual(git(["status", "--porcelain"], worker), status)
        self.assertEqual(git(["rev-parse", "HEAD"], worker), head)
        self.assertEqual((worker / ".git" / "index").stat().st_mtime_ns, index)
        self.assertEqual(snapshot(self.base / "state"), files)
