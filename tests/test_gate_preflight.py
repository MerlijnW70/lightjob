import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_deliver_clone import PASS, CloneCase
from test_lightjob import GATE_ANSWER, git


MARKER = "TO" + "DO"


class GatePreflightTests(CloneCase):
    def test_clean_and_base_commit_omit_preflight(self):
        self.worker()
        base_out = self.app.gate(self.job, str(self.worker()), full=True)
        self.assertNotIn("preflight", base_out)

        self.work()
        clean_out = self.app.gate(self.job, str(self.worker()), full=True)
        self.assertNotIn("preflight", clean_out)

    def test_outside_scope_comment_and_shortcut_reported_on_full_gate_only(self):
        self.work({
            "src/app.py": f"def answer():\n    # {MARKER}: fix\n    return 42\n",
            "other/extra.txt": "outside\n",
        })
        fast_out = self.app.gate(self.job, str(self.worker()), full=False)
        self.assertNotIn("preflight", fast_out)

        full_out = self.app.gate(self.job, str(self.worker()), full=True)
        self.assertIn("preflight", full_out)
        pre = full_out["preflight"]
        self.assertEqual(pre["outside"], ["other/extra.txt"])
        self.assertEqual(len(pre["comments"]), 1)
        self.assertEqual(len(pre["shortcuts"]), 1)

        worker = self.worker()
        (worker / "other" / "extra.txt").unlink()
        (worker / "src" / "app.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
        git(["add", "-A"], worker)
        git(["commit", "--quiet", "-m", "clean up"], worker)

        fixed_out = self.app.gate(self.job, str(worker), full=True)
        self.assertNotIn("preflight", fixed_out)


class GatePreflightCommentsAllowedTests(CloneCase):
    gate_lines = ["comments: allowed", GATE_ANSWER, "fast: " + PASS]

    def test_comments_allowed_omits_preflight(self):
        self.work({"src/app.py": "def answer():\n    # allowed note\n    return 42\n"})
        out = self.app.gate(self.job, str(self.worker()), full=True)
        self.assertNotIn("preflight", out)


if __name__ == "__main__":
    unittest.main()
