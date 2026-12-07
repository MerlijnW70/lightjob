import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

from lightjob.jobs import Lightjob
from lightjob.server import brief_answer, compact, dumps, judge_answer, serve, tool_result
from lightjob.store import read_json
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import ROOT, JobCase, git, load_tests

LONG = "# " + "x" * 150
NOTES = "# Notes\n\nBuilt answer().\n\n## Deviations\n\nR1: returns 42 a little early.\n"


def call(app, name, job):
    result = tool_result(app, {"name": name, "arguments": {"job": job}})
    return result["content"][0]["text"]


class CloseAnswerTests(JobCase):
    def test_job_close_answers_the_summary(self):
        result = tool_result(self.app, {"name": "job_close", "arguments": {"job": self.job, "reason": "done"}})
        self.assertFalse(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"])["state"], "closed")
        again = tool_result(self.app, {"name": "job_close", "arguments": {"job": self.job, "reason": "done"}})
        self.assertTrue(again["isError"])
        self.assertIn(f"job {self.job} is closed", again["content"][0]["text"])

    def test_job_close_needs_a_reason(self):
        result = tool_result(self.app, {"name": "job_close", "arguments": {"job": self.job}})
        self.assertTrue(result["isError"])
        self.assertIn("reason", result["content"][0]["text"])

    def test_unknown_tool_names_seventeen_tools(self):
        result = tool_result(self.app, {"name": "job_nope", "arguments": {}})
        self.assertIn("seventeen job_ tools", result["content"][0]["text"])


class CompactTests(unittest.TestCase):
    def test_dumps_has_no_spaces_or_indentation(self):
        self.assertEqual(dumps({"a": [1, 2], "b": {"c": "d e"}}), '{"a":[1,2],"b":{"c":"d e"}}')

    def test_compact_drops_empty_lists_and_objects_at_every_depth(self):
        value = {"a": [], "b": {}, "c": {"d": [], "e": {}}, "f": 0, "g": "", "h": None, "i": False,
                 "j": [[], {}, {"k": []}], "l": {"m": [1], "n": {}}}
        self.assertEqual(compact(value), {"f": 0, "g": "", "h": None, "i": False, "j": [[], {}, {}],
                                          "l": {"m": [1]}})

    def test_compact_keeps_scalars(self):
        self.assertEqual(compact(7), 7)
        self.assertEqual(compact([1, "a"]), [1, "a"])

    def test_serve_writes_compact_lines(self):
        out = io.BytesIO()
        serve(None, io.BytesIO(b'{"jsonrpc": "2.0", "id": 1, "method": "ping"}\n'), out)
        self.assertEqual(out.getvalue(), b'{"jsonrpc":"2.0","id":1,"result":{}}\n')


class BriefAnswerTests(JobCase):
    def test_brief_leaves_out_empties_and_rounds_without_verdict(self):
        self.app.deliver(self.job, self.delivery({"src/app.py": "def answer():\n    return 41\n"}))
        self.app.verdict(self.job, False, "answer() returns 41", [])
        self.app.deliver(self.job, self.delivery(self.good_files()))
        full = self.app.brief(self.job)
        answer = json.loads(call(self.app, "job_brief", self.job))
        self.assertEqual(answer, brief_answer(full))
        self.assertNotIn("examples", answer)
        self.assertNotIn("edge_cases", answer)
        self.assertNotIn("env", answer)
        self.assertNotIn("keep", answer["gate"])
        self.assertNotIn("siblings", answer["gate"])
        self.assertEqual(answer["gate"]["commands"], full["gate"]["commands"])
        self.assertEqual(answer["requirements"], full["requirements"])
        self.assertEqual(answer["rules"], full["rules"])
        first = full["rounds"][0]
        self.assertEqual(answer["rounds"], [{"delivery": 1, "sha256": first["sha256"],
                                             "delivered": first["delivered"], "verdict": "fail",
                                             "reason": "answer() returns 41"}])

    def test_brief_without_verdicts_has_no_rounds(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        answer = json.loads(call(self.app, "job_brief", self.job))
        self.assertNotIn("rounds", answer)
        self.assertEqual(answer["title"], "answer")


class JudgeAnswerTests(JobCase):
    def test_passing_judge_answer(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        text = call(self.app, "job_judge", self.job)
        answer = json.loads(text)
        self.assertEqual(text, dumps(answer))
        report = read_json(answer["report"])
        seconds = report["checks"]["gate"]["commands"][0]["seconds"]
        self.assertEqual(answer, {"passed": True, "checks": {"apply": {"passed": True}, "scope": {"passed": True},
                                                             "gate": {"passed": True}, "mutants": {"passed": True}},
                                  "gate": [[0, seconds]], "open_items": [], "report": answer["report"]})
        self.assertEqual(Path(answer["report"]), self.base / "state" / "jobs" / self.job / "reports" / "1.json")
        self.assertEqual(text.count(answer["report"].replace("\\", "\\\\")), 1)

    def test_open_items_are_cut_rows(self):
        files = {"src/app.py": "def answer():\n    " + LONG + "\n    return 42\n"}
        self.app.deliver(self.job, self.delivery(files, notes=NOTES))
        answer = json.loads(call(self.app, "job_judge", self.job))
        self.assertEqual(answer["open_items"], [["item-1", "comment", "src/app.py", 2, LONG[:120]],
                                                ["item-2", "deviation", "notes.md", None,
                                                 "R1: returns 42 a little early."]])
        self.assertEqual(len(answer["open_items"][0][4]), 120)

    def test_scope_failure_names_the_outside_paths(self):
        files = {**self.good_files(), "README.md": "changed\n"}
        self.app.deliver(self.job, self.delivery(files))
        answer = json.loads(call(self.app, "job_judge", self.job))
        self.assertFalse(answer["passed"])
        self.assertEqual(answer["checks"]["scope"], {"passed": False, "failed": ["README.md"]})
        self.assertEqual(answer["checks"]["gate"], {"passed": True})

    def test_patch_that_does_not_apply(self):
        dir_ = self.delivery({"src/app.py": "def answer():\n    return 7\n"},
                             extra_commit={"src/app.py": "def answer():\n    return 42\n"})
        self.app.deliver(self.job, dir_)
        report = self.app.judge(self.job)
        answer = judge_answer(report)
        not_run = "not run: the patches did not apply"
        tail = "\n".join(report["checks"]["apply"]["detail"].splitlines()[-20:])
        self.assertIn("patch does not apply", tail)
        self.assertEqual(len(tail.splitlines()), min(20, len(report["checks"]["apply"]["detail"].splitlines())))
        self.assertEqual(answer["checks"], {"apply": {"passed": False, "failed": report["checks"]["apply"]["detail"]},
                                            "scope": {"passed": False, "failed": not_run},
                                            "gate": {"passed": False, "failed": f"{not_run}\n{tail}"},
                                            "mutants": {"passed": False, "failed": not_run}})
        self.assertTrue(answer["checks"]["apply"]["failed"])
        self.assertEqual(answer["gate"], [])


class FailedGateTests(JobCase):
    gate_lines = ["python -c \"print('first')\"",
                  "python -c \"import sys; [print('line', i) for i in range(30)]; sys.exit(3)\""]

    def test_failed_command_gives_its_last_twenty_log_lines(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        answer = json.loads(call(self.app, "job_judge", self.job))
        tail = "\n".join(f"line {i}" for i in range(10, 30))
        self.assertEqual(answer["checks"]["gate"], {"passed": False, "failed": [[2, tail]]})
        report = read_json(answer["report"])
        seconds = [c["seconds"] for c in report["checks"]["gate"]["commands"]]
        self.assertEqual(answer["gate"], [[0, seconds[0]], [3, seconds[1]]])
        self.assertFalse(answer["passed"])


class SizeTests(unittest.TestCase):
    start_first = True

    def test_answers_on_the_compact_spec_are_at_most_half(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            commit = git(["log", "-1", "--format=%H", "--", "docs/spec-compact.md"], ROOT)
            app = Lightjob(base / "state")
            job = app.post("docs/spec-compact.md", str(ROOT), commit, 1, "compact answers")["id"]
            worker = base / "worker"
            git(["clone", "--quiet", "--no-checkout", str(ROOT), str(worker)], base)
            git(["checkout", "--quiet", commit], worker)
            git(["rm", "--quiet", *sorted(p.name for p in (worker / "tests").glob("test_*.py"))], worker / "tests")
            (worker / "tests" / "test_probe.py").write_text(
                "import unittest\n\n\nclass ProbeTests(unittest.TestCase):\n    def test_probe(self):\n"
                "        self.assertTrue(True)\n", encoding="utf-8")
            git(["add", "-A"], worker)
            git(["commit", "--quiet", "-m", "probe"], worker)
            out = base / "delivery"
            git(["format-patch", "--quiet", f"{commit}..HEAD", "-o", str(out / "patches")], worker)
            (out / "notes.md").write_text("# Notes\n\nA probe test.\n\n## Deviations\n\nR4: a probe only.\n",
                                          encoding="utf-8")
            (out / "gate.log").write_text("worker log\n", encoding="utf-8")
            app.deliver(job, str(out))
            judge_after = len(call(app, "job_judge", job).encode("utf-8"))
            path = app.store.report_path(job, 1)
            judge_before = len(json.dumps({**read_json(path), "path": str(path)}, indent=2).encode("utf-8"))
            brief_after = len(call(app, "job_brief", job).encode("utf-8"))
            brief_before = len(json.dumps(app.brief(job), indent=2).encode("utf-8"))
            print(f"\njob_judge bytes before {judge_before} after {judge_after}")
            print(f"job_brief bytes before {brief_before} after {brief_after}")
            self.assertLessEqual(2 * judge_after, judge_before)
            self.assertLess(brief_after, brief_before)

