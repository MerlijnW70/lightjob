import json
import sys
from pathlib import Path

from lightjob.judge import parse_spec
from lightjob.server import brief_answer, tool_result
from lightjob.store import LightjobError
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import GATE_ANSWER, JobCase, git, load_tests, make_spec

FAST = "python -c \"import sys; sys.exit(7)\""
PASS = "python -c \"pass\""
ITERATE = "Iterate with job_gate; run it with full=true once before delivering."


class FastGateCase(JobCase):
    gate_lines = [GATE_ANSWER, "fast: " + FAST, PASS]

    def clone(self):
        worker = self.base / "mine"
        if worker.exists():
            return worker
        git(["clone", "--quiet", str(self.repo), str(worker)], self.base)
        (worker / "src" / "app.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
        return worker

    def gate(self, **extra):
        result = tool_result(self.app, {"name": "job_gate",
                                        "arguments": {"job": self.job, "dir": str(self.clone()), **extra}})
        return result["isError"], result["content"][0]["text"]


class FastGateTests(FastGateCase):
    def test_fast_lines_are_their_own_gate(self):
        gate = parse_spec(self.spec_text())
        self.assertEqual(gate.fast, [FAST])
        self.assertEqual(gate.commands, [GATE_ANSWER, PASS])

    def test_job_gate_runs_the_fast_gate_by_default(self):
        error, text = self.gate()
        self.assertFalse(error, text)
        answer = json.loads(text)
        self.assertEqual(answer, {"gate": "fast", "commands": [[7, answer["commands"][0][1], ""]]})

    def test_full_true_runs_the_full_gate(self):
        error, text = self.gate(full=True)
        self.assertFalse(error, text)
        answer = json.loads(text)
        self.assertEqual(answer["gate"], "full")
        self.assertEqual([row[0] for row in answer["commands"]], [0, 0])
        self.assertEqual([len(row) for row in answer["commands"]], [2, 2])

    def test_full_false_is_the_fast_gate(self):
        self.assertEqual(json.loads(self.gate(full=False)[1])["gate"], "fast")

    def test_full_must_be_a_boolean(self):
        error, text = self.gate(full="yes")
        self.assertTrue(error)
        self.assertEqual(text, "full must be true or false")

    def test_judge_runs_only_the_full_gate(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        report = self.app.judge(self.job)
        commands = report["checks"]["gate"]["commands"]
        self.assertEqual([c["command"] for c in commands], [GATE_ANSWER, PASS])
        self.assertEqual([c["exit_code"] for c in commands], [0, 0])
        self.assertTrue(report["checks"]["gate"]["passed"])

    def test_brief_lists_fast_commands_and_the_iterate_rule(self):
        brief = self.app.brief(self.job)
        self.assertEqual(brief["gate"]["fast"], [FAST])
        self.assertEqual(brief["gate"]["commands"], [GATE_ANSWER, PASS])
        self.assertEqual(brief["rules"][-2], ITERATE)
        self.assertEqual(brief_answer(brief)["gate"]["fast"], [FAST])


class FullOnlyGateTests(FastGateCase):
    gate_lines = [GATE_ANSWER]

    def test_without_fast_lines_job_gate_runs_the_full_gate(self):
        for extra in ({}, {"full": True}, {"full": False}):
            error, text = self.gate(**extra)
            self.assertFalse(error, text)
            answer = json.loads(text)
            self.assertEqual(answer["gate"], "full")
            self.assertEqual([row[0] for row in answer["commands"]], [0])

    def test_brief_without_fast_lines(self):
        brief = self.app.brief(self.job)
        self.assertEqual(brief["gate"]["fast"], [])
        self.assertNotIn("fast", brief_answer(brief)["gate"])


class EmptyFastLineTests(FastGateCase):
    def test_parse_refuses_an_empty_fast_line(self):
        for line in ("fast:", "fast:   "):
            with self.assertRaises(LightjobError) as caught:
                parse_spec(make_spec([GATE_ANSWER, line]))
            self.assertIn("'fast:'", str(caught.exception))
            self.assertIn("must name a command after fast:", str(caught.exception))

    def test_post_refuses_an_empty_fast_line(self):
        (self.repo / "docs" / "other.md").write_text(make_spec([GATE_ANSWER, "fast:"]), encoding="utf-8")
        git(["add", "-A"], self.repo)
        git(["commit", "--quiet", "-m", "other spec"], self.repo)
        with self.assertRaises(LightjobError) as caught:
            self.app.post("docs/other.md", str(self.repo), git(["rev-parse", "HEAD"], self.repo), 1, "other")
        self.assertIn("the gate line 'fast:' must name a command after fast:", str(caught.exception))
