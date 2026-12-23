import io
import json
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from lightjob import jobs, mutants
from lightjob.jobs import Lightjob
from lightjob.judge import comment_hits, new_lines
from lightjob.server import TOOL_NAMES, main, prune_text, resume_answer, resume_text, tool_result
from lightjob.store import LightjobError, read_json
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_prune_cli
from test_deliver_clone import PASS, CloneCase
from test_drafts_pause import DraftCase
from test_lightjob import GATE_ANSWER, JobCase, git, head_of, load_tests
from test_merge import MergeCase

SPOIL = "python -c \"open('README.md', 'a').write('x')\""
OTHER = {"src/app.py": "def answer():\n    return 41\n"}


def before_lock(app, act):
    real = app.store.lock

    @contextmanager
    def lock():
        app.store.lock = real
        act()
        with real():
            yield

    app.store.lock = lock


def call(app, name, **arguments):
    result = tool_result(app, {"name": name, "arguments": arguments})
    return result["isError"], result["content"][0]["text"]


class VerdictTests(JobCase):
    gate_lines = [GATE_ANSWER, "mutants: off"]

    def deliver(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))

    def decided(self):
        return [v["delivery"] for v in self.app.store.load_job(self.job)["verdicts"]]

    def decide(self, passed=False, **delivery):
        return call(self.app, "job_verdict", job=self.job, reason="no", **{"pass": passed}, **delivery)

    def test_r1_e1_a_verdict_lands_only_on_the_delivery_that_was_meant(self):
        self.deliver()
        self.app.judge(self.job)
        self.assertEqual(self.decide(delivery=True),
                         (True, f"delivery must be 1, the latest delivery of job {self.job}, got True"))
        self.deliver()
        waits = (f"delivery 1 of job {self.job} is judged and has no verdict, but delivery {{0}} came after it and is "
                 "not judged; give delivery ({0}) to record a verdict for it")
        self.assertEqual(self.decide(), (True, waits.format(2)))
        for value in (1, 3, 2.0, "2", False):
            self.assertEqual(self.decide(delivery=value),
                             (True, f"delivery must be 2, the latest delivery of job {self.job}, got {value!r}"))
        self.assertEqual(self.decide(True, delivery=2), (True, "no judge report for delivery 2; call job_judge first"))
        self.assertEqual(self.decided(), [])
        self.assertFalse(self.decide(delivery=2)[0])
        self.assertEqual(self.decided(), [2])
        self.deliver()
        self.assertEqual(self.decide(), (True, waits.format(3)))
        self.app.judge(self.job)
        self.assertFalse(self.decide()[0])
        self.assertEqual(self.decided(), [2, 3])
        schema = TOOL_NAMES["job_verdict"]["inputSchema"]
        self.assertEqual((schema["properties"]["delivery"]["type"], schema["required"]), ("integer", ["job", "pass"]))

    def test_r1_no_number_is_needed_when_every_report_has_its_verdict(self):
        self.deliver()
        self.app.judge(self.job)
        for _ in range(2):
            self.assertFalse(self.decide()[0])
            self.deliver()
        self.assertEqual(self.decided(), [1, 2])


class MergedTests(MergeCase):
    gate_lines = [GATE_ANSWER, "mutants: off", "timeout: 30"]

    def test_r2_a_merged_job_takes_no_delivery_before_the_copy_and_under_the_lock(self):
        delivery, packed, real = self.delivery(OTHER), [], self.app._pack
        self.app._pack = lambda *args: packed.append(args) or real(*args)
        before_lock(self.app, lambda: Lightjob(self.base / "state").merge(self.job))
        messages = []
        for arguments in ({"directory": delivery}, {"directory": delivery}, {"clone": "nowhere"}):
            with self.assertRaises(LightjobError) as raised:
                self.app.deliver(self.job, **arguments)
            messages.append(str(raised.exception))
        self.assertEqual(messages, [f"job {self.job} is already merged at HEAD {head_of(self.repo)}; "
                                    "post a new job for more work"] * 3)
        folder = self.app.store.job_dir(self.job) / "deliveries"
        self.assertEqual((len(packed), len(self.job_json()["deliveries"]), [p.name for p in folder.iterdir()]),
                         (1, 1, ["1"]))


class CloneRuleTests(CloneCase):
    def test_r3_a_merge_commit_is_refused_until_the_work_is_rebased(self):
        first, worker = self.work(), self.worker()
        git(["checkout", "--quiet", "--detach", self.commit], worker)
        self.work({"src/extra.py": "X = 1\n"})
        git(["merge", "--quiet", "-m", "join", first], worker)
        merge = git(["rev-parse", "HEAD"], worker)
        self.work({"src/more.py": "Y = 1\n"})
        self.full_gate()
        self.refused(rf"has the merge commit {merge} between the base commit {self.commit} and HEAD, .*; "
                     r"rebase your work onto the base commit, then deliver$")
        git(["rebase", "--quiet", self.commit], worker)
        self.full_gate()
        self.assertEqual(len(list((Path(self.send()["delivery"]["files"]) / "patches").iterdir())), 3)

    def test_r4_a_job_that_moved_while_the_patches_were_made_is_refused(self):
        self.work()
        self.full_gate()
        self.app.question(self.job, "which base?")
        (self.repo / "docs" / "spec.md").write_text(self.spec_text() + "\nMoved.\n", encoding="utf-8")
        git(["commit", "--quiet", "-am", "spec v2"], self.repo)
        moved = head_of(self.repo)
        before_lock(self.app, lambda: self.app.answer(self.job, "q1", "a new one", "docs/spec.md", moved))
        with self.assertRaisesRegex(LightjobError, f"moved from base commit {self.commit} to {moved} while"):
            self.send()
        job = self.app.store.load_job(self.job)
        self.assertEqual((job["commit"], job["deliveries"], len(job["versions"])), (moved, [], 2))
        self.assertEqual(list((self.app.store.job_dir(self.job) / "deliveries").iterdir()), [])

    def test_r10_the_gate_warns_about_each_line_that_the_judge_flags(self):
        self.work({"src/.gitattributes": "*.py -diff\n", "src/app.py": "def answer():\n    # note\n    return 42\n"})
        warned = self.full_gate()["preflight"]["comments"]
        self.send()
        items = self.app.judge(self.job)["open_items"]
        self.assertEqual([(i["kind"], i["file"], i["line"], i["text"]) for i in items],
                         [("comment", "src/app.py", 2, "# note")])
        self.assertEqual(warned, [{key: items[0][key] for key in ("file", "line", "text", "markers")}])


class DirtyGateTests(CloneCase):
    gate_lines = [GATE_ANSWER, SPOIL, "fast: " + PASS]

    def test_r5_e3_a_full_gate_with_uncommitted_changes_backs_no_delivery(self):
        head, worker = self.work(), self.worker()
        (worker / "scratch.txt").write_text("mine\n", encoding="utf-8")
        (worker / "README.md").write_text("changed\n", encoding="utf-8")
        self.assertNotIn("dirty", self.app.gate(self.job, str(worker)))
        answers = [self.full_gate()]
        git(["reset", "--quiet", "--hard"], worker)
        self.refused("^no job_gate with full=true ran on clone ")
        answers.append(self.full_gate())
        git(["add", "README.md"], worker)
        answers.append(self.full_gate())
        git(["reset", "--quiet", "--hard"], worker)
        self.assertEqual([[row[0] for row in a["commands"]] for a in answers], [[0, 0]] * 3)
        runs = [read_json(self.gates() / str(n) / "run.json") for n in (1, 2, 3)]
        self.assertEqual([[a.get("dirty", "absent") for a in rows] for rows in (answers, runs)],
                         [[True, "absent", True]] * 2)
        self.assertEqual(self.app.gate_run(self.job, worker.resolve(), head), runs[1])
        self.assertEqual(self.send()["delivery"]["n"], 1)


class BrokenJobTests(DraftCase):
    def test_r6_e2_a_broken_job_is_named_and_stops_no_listing(self):
        closed = self.post()["id"]
        self.app.close(closed, "done")
        folder, real = self.app.store.job_dir(closed) / "work", self.app.store.load_job
        folder.mkdir()
        listings = [self.app.status, lambda: self.app.resume(repo=str(self.repo)),
                    lambda: self.app.prune(dry_run=True)]
        for listing in listings:
            self.assertNotIn("broken", listing())
        path = self.app.store.job_dir("3") / "job.json"
        path.parent.mkdir()
        shape, faults = "job.json is not a JSON object", []

        def load(job_id):
            if job_id == "3" and faults:
                raise faults[0]
            return real(job_id)

        self.app.store.load_job = load
        for data, fault, error in ((b"{", None, "Expecting property name"), (b"\xff", None, "'utf-8' codec"),
                                   (b"[]", None, shape), (b"null", None, shape),
                                   (b"{}", PermissionError(13, "in use"), "in use"),
                                   (b"{}", LightjobError("job 3 is gone"), "job 3 is gone")):
            path.write_bytes(data)
            faults[:] = [fault] if fault else []
            status, resumed, pruned = [listing() for listing in listings]
            self.assertEqual([[j["id"] for j in status["jobs"]], [j["id"] for j in resumed["jobs"]],
                              [p["path"] for p in pruned["pruned"]]], [["1", "2"], ["1"], [str(folder)]])
            self.assertEqual([list(b) for b in status["broken"]], [["job", "error"]])
            self.assertEqual((status["broken"][0]["job"], error in status["broken"][0]["error"]), ("3", True))
            self.assertEqual([resumed["broken"], pruned["broken"]], [status["broken"]] * 2)
            self.assertEqual(resume_text(self.app, None), "")
        short = json.loads(call(self.app, "job_status", limit=1)[1])
        self.assertEqual(short, {"jobs": status["jobs"][1:], "total": 2, "more": 1, "broken": status["broken"]})
        self.assertEqual(resume_answer({**resumed, "jobs": [1, 2]}, limit=1)["broken"], status["broken"])
        self.app.prune()
        self.assertFalse(folder.exists())

    def test_r7_a_draft_of_another_shape_is_not_listed(self):
        good = self.draft(self.repo, "docs/new.md", "2030", warnings=2)
        bad = [[good], "text", None, *({k: v for k, v in good.items() if k != key} for key in good if key != "commit"),
               *({**good, key: 5} for key in ("repo", "rel", "linted")),
               *({**good, "warnings": value} for value in (True, 2.0, "2", None))]
        for number, value in enumerate([*bad, good]):
            self.plant(f"{number:02}.json", value)
        for repo in (None, str(self.repo)):
            self.assertEqual(self.app.drafts(repo), [{**good, "missing": True}])

    def test_r8_e4_a_bounty_is_a_finite_number(self):
        for value in (float("inf"), float("-inf"), float("nan"), 0, True, "5"):
            self.assertEqual(call(self.app, "job_post", spec="docs/spec.md", repo=str(self.repo), commit=self.commit,
                                  title="t", bounty=value), (True, f"bounty must be a positive number, got {value!r}"))
        self.assertEqual(self.app.store.job_ids(), [self.job])
        for value in (0.5, 10 ** 400):
            self.assertEqual(jobs._number(value, "bounty"), value)


class PruneCloneTests(JobCase):
    make_worker_clone = test_prune_cli.PruneTests.make_worker_clone
    finish_job_with_clone = test_prune_cli.PruneTests.finish_job_with_clone
    post_extra = test_prune_cli.PruneTests.post_extra

    def finish(self, merge):
        worker = self.make_worker_clone("w-work").resolve()
        self.finish_job_with_clone(self.job, worker, merge=merge)
        return worker, self.app.store.load_job(self.job)

    def pruned(self, **options):
        result = self.app.prune(clones=True, **options)
        return [p["path"] for p in result["pruned"] if p["kind"] == "clone"], result.get("kept", [])

    def test_r9_e5_a_paid_job_that_will_not_be_merged_can_be_closed(self):
        worker, paid = self.finish(merge=False)
        (self.repo / "src" / "app.py").write_text("def answer():\n    return 1\n", encoding="utf-8")
        git(["commit", "--quiet", "-am", "moved on"], self.repo)
        self.assertFalse(self.app.merge(self.job)["merged"])
        before = self.app.store.load_job(self.job)
        with self.assertRaisesRegex(LightjobError, "is paid; a paid job cannot be paused"):
            self.app.close(self.job, "later", paused=True)
        self.assertEqual(self.app.store.load_job(self.job), before)
        self.assertEqual([j["id"] for j in self.app.resume()["jobs"]], [self.job])
        self.assertEqual(self.app.close(self.job, "not needed")["state"], "paid")
        job = self.app.store.load_job(self.job)
        self.assertEqual((job["merge_due"], job["closed"]["reason"], sorted(job["closed"])),
                         (False, "not needed", ["closed", "reason"]))
        self.assertEqual(self.app.resume()["jobs"], [])
        with self.assertRaisesRegex(LightjobError, "is closed: not needed$"):
            self.app.merge(self.job)
        old = {key: value for key, value in paid.items() if key != "merge_due"}
        for unclosable in (job, old):
            self.app.store.save_job(unclosable)
            with self.assertRaisesRegex(LightjobError, "is paid; only a job that is neither paid nor closed, or a paid"):
                self.app.close(self.job, "again")
        self.app.store.save_job(job)
        second = self.post_extra("same clone")
        self.app.store.save_job({**paid, "id": second, "merge_due": False})
        self.app._record_clone(second, worker, head_of(worker))
        self.assertEqual(self.pruned(), ([], []))
        self.app.store.save_job({**paid, "merge_due": False})
        self.assertEqual(self.pruned(dry_run=True), ([str(worker)], []))

    def test_r6_r11_e7_no_clone_is_removed_while_a_job_is_broken(self):
        worker, paid = self.finish(merge=True)
        path = self.app.store.job_dir("7") / "job.json"
        path.parent.mkdir()
        path.write_text("{", encoding="utf-8")
        error = self.app.status()["broken"][0]["error"]
        kept = [{"job": self.job, "path": str(worker), "why": jobs.UNREAD_JOB}]
        self.assertIn("a job file could not be read", jobs.UNREAD_JOB)
        for dry_run in (True, False):
            self.assertEqual(self.pruned(dry_run=dry_run), ([], kept))
        out = io.StringIO()
        main(["--dir", str(self.app.store.root), "--prune", "--clones"], stdout=out)
        self.assertEqual(out.getvalue(), f"lightjob: nothing to prune (state {self.app.store.root}).\n"
                                         f"kept {self.job} {worker}: {jobs.UNREAD_JOB}\nbroken 7: {error}\n")
        (worker / "note.txt").write_text("mine\n", encoding="utf-8")
        self.assertEqual(self.pruned(), ([], [{**kept[0], "why": "untracked files"}]))
        (worker / "note.txt").unlink()
        self.app.store.save_job({**paid, "id": "7", "payment": None})
        self.app._record_clone("7", worker, head_of(worker))
        self.assertEqual(self.pruned(), ([], []))
        self.app._record_clone("7", self.base, "")
        self.assertEqual(self.pruned(), ([str(worker)], []))
        self.assertFalse(worker.exists())


class TextTests(unittest.TestCase):
    def test_r11_kept_and_broken_follow_the_errors_and_do_not_count_as_errors(self):
        result = {"dirs": 1, "jobs": 1, "bytes": 5, "errors": [], "kept": [{"job": "1", "path": "p", "why": "w"}] * 2,
                  "broken": [{"job": "2", "error": "e"}] * 2}
        app = SimpleNamespace(store=SimpleNamespace(root="S"), prune=lambda **options: result)
        head = "lightjob: pruned 1 dir(s) across 1 job(s), 5 bytes (state S).\n"
        rest = "kept 1 p: w\n" * 2 + "broken 2: e\n" * 2
        self.assertEqual(prune_text(app), (head + rest, False))
        result["errors"] = [{"job": "3", "path": "q", "error": "locked"}]
        self.assertEqual(prune_text(app), (head + "error 3 q: locked\n" + rest, True))

    def test_r12_e6_a_quoted_path_is_read_as_the_real_name(self):
        diff = '+++ "b/src/a\\tb.py"\n@@ -0,0 +1 @@\n+# note\n'
        self.assertEqual(comment_hits(diff),
                         [{"file": "src/a\tb.py", "line": 1, "text": "# note", "markers": ["comment"]}])
        self.assertEqual(mutants.mutant_paths(diff), {"src/a\tb.py": {1}})
        for quoted, name in ((r'"b/caf\303\251.py"', "caf\u00e9.py"), (r'"b/q\"\\n \nz.py"' + "\t", 'q"\\n \nz.py')):
            self.assertEqual(list(new_lines(f"+++ {quoted}\n@@ -0,0 +1 @@\n+x")),
                             [(name, 1, None, False), (name, 1, "x", True)])
        self.assertEqual(list(new_lines('+++ "a/b\\t.py"\n@@ -0,0 +1 @@\n+x')), [])


if __name__ == "__main__":
    unittest.main()
