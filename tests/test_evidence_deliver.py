import json
import sys
import unittest
from pathlib import Path

from lightjob.judge import parse_evidence
from lightjob.server import tool_result
from lightjob.store import LightjobError
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_deliver_clone import NOTES, CloneCase
from test_evidence import evidence_spec
from test_lightjob import FENCE, GATE_ANSWER, make_spec


class EvidencePrefixTests(unittest.TestCase):
    def test_leading_evidence_prefix_is_stripped(self):
        items = parse_evidence(evidence_spec([
            "evidence/sample.html: rendered html",
            r"evidence\shots/drop.png: nested shot",
            "plain.txt: plain log",
        ]))
        self.assertEqual(items, [
            {"file": "sample.html", "text": "rendered html"},
            {"file": "shots/drop.png", "text": "nested shot"},
            {"file": "plain.txt", "text": "plain log"},
        ])

    def test_empty_after_prefix_and_duplicate_after_prefix_are_refused(self):
        with self.assertRaisesRegex(LightjobError, "malformed"):
            parse_evidence(evidence_spec(["evidence/: empty"]))
        with self.assertRaisesRegex(LightjobError, "lists a.png twice"):
            parse_evidence(evidence_spec(["a.png: first", "evidence/a.png: second"]))


class DeliverCloneEvidenceTests(CloneCase):
    def spec_text(self):
        return make_spec([GATE_ANSWER], [FENCE + "lightjob-evidence", "evidence/out/sample.txt: output file", FENCE, ""])

    def test_deliver_clone_with_evidence_passes_judge(self):
        self.work()
        self.full_gate()
        ev = self.base / "ev"
        (ev / "out").mkdir(parents=True)
        (ev / "out" / "sample.txt").write_text("hello evidence\n", encoding="utf-8")

        result = tool_result(self.app, {"name": "job_deliver", "arguments": {
            "job": self.job, "clone": str(self.worker()), "notes": NOTES, "evidence": str(ev)}})
        self.assertFalse(result["isError"], result)
        report = self.app.judge(self.job)
        self.assertTrue(report["checks"]["evidence"]["passed"], report["checks"]["evidence"])
        self.assertEqual(report["checks"]["evidence"]["files"][0]["file"], "out/sample.txt")

    def test_evidence_without_clone_or_non_directory_is_refused(self):
        with self.assertRaisesRegex(LightjobError, "evidence goes with clone"):
            self.app.deliver(self.job, directory=str(self.base), evidence=str(self.base))

        self.work()
        self.full_gate()
        missing = self.base / "missing-ev"
        with self.assertRaisesRegex(LightjobError, "is not a directory"):
            self.app.deliver(self.job, clone=str(self.worker()), notes=NOTES, evidence=str(missing))

        regular = self.base / "not-a-dir.txt"
        regular.write_text("x", encoding="utf-8")
        with self.assertRaisesRegex(LightjobError, "is not a directory"):
            self.app.deliver(self.job, clone=str(self.worker()), notes=NOTES, evidence=str(regular))


if __name__ == "__main__":
    unittest.main()
