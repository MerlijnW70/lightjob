import sys
import unittest
from pathlib import Path

from lightjob.judge import GATE_OPTIONS, MAX_DIFF, MIN_DIFF, diff_stats, parse_spec
from lightjob.server import judge_answer
from lightjob.store import LightjobError

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_deliver_clone import PASS, CloneCase
from test_lightjob import GATE_ANSWER, git, make_spec


class ParseMaxDiffTests(unittest.TestCase):
    def test_constants_and_gate_options(self):
        self.assertEqual(MIN_DIFF, 1)
        self.assertEqual(MAX_DIFF, 100000)
        self.assertIn("max-diff", GATE_OPTIONS)

    def test_parse_spec_valid_and_default(self):
        self.assertIsNone(parse_spec(make_spec([GATE_ANSWER])).max_diff)
        self.assertEqual(parse_spec(make_spec(["max-diff: 1", GATE_ANSWER])).max_diff, 1)
        self.assertEqual(parse_spec(make_spec(["max-diff: 100000", GATE_ANSWER])).max_diff, 100000)
        spec = parse_spec(make_spec(["max-rounds: 3", "max-diff: 25", "timeout: 60", GATE_ANSWER]))
        self.assertEqual(spec.max_rounds, 3)
        self.assertEqual(spec.max_diff, 25)
        self.assertEqual(spec.timeout, 60.0)

    def test_parse_spec_rejects_invalid_values(self):
        for bad in ("0", "-5", "100001", "abc", "", "1.5", "+5"):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(LightjobError, "must read max-diff"):
                    parse_spec(make_spec([f"max-diff: {bad}".strip(), GATE_ANSWER]))


class DiffStatsTests(unittest.TestCase):
    def test_example_from_spec(self):
        sample = "--- a/x.py\n+++ b/x.py\n@@ -1 +1,2 @@\n-old\n+new\n+more\n"
        self.assertEqual(diff_stats(sample), {"added": 2, "removed": 1, "total": 3})

    def test_empty_headers_context_and_crlf(self):
        self.assertEqual(diff_stats(""), {"added": 0, "removed": 0, "total": 0})
        diff = (
            "diff --git a/src/a.py b/src/a.py\n"
            "index 1111111..2222222 100644\n"
            "--- a/src/a.py\n"
            "+++ b/src/a.py\n"
            "@@ -1,3 +1,4 @@\n"
            " keep_one\n"
            "-drop_one\n"
            "+add_one\n"
            "+add_two\n"
            " keep_two\n"
            "diff --git a/src/b.py b/src/b.py\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/src/b.py\n"
            "@@ -0,0 +1,2 @@\n"
            "+only_line\n"
            "+++not_a_header\n"
        )
        expected = {"added": 4, "removed": 1, "total": 5}
        self.assertEqual(diff_stats(diff), expected)
        self.assertEqual(diff_stats(diff.replace("\n", "\r\n")), expected)


class MaxDiffUnsetTests(CloneCase):
    gate_lines = ["mutants: off", GATE_ANSWER, "fast: " + PASS]

    def test_brief_preflight_and_judge_omit_diff_when_unset(self):
        self.assertNotIn("max_diff", self.app.brief(self.job)["gate"])
        self.work({"src/app.py": "def answer():\n    return 42\n", "other/extra.txt": "outside\n"})
        pre_out = self.full_gate()
        self.assertIn("preflight", pre_out)
        self.assertNotIn("diff", pre_out["preflight"])

        worker = self.worker()
        (worker / "other" / "extra.txt").unlink()
        git(["add", "-u", "other/extra.txt"], worker)
        git(["commit", "--quiet", "-m", "drop extra"], worker)
        clean_out = self.full_gate()
        self.assertNotIn("preflight", clean_out)
        self.send()
        report = self.app.judge(self.job)
        self.assertTrue(report["passed"])
        self.assertNotIn("diff", report["checks"])


class MaxDiffEnforcementTests(CloneCase):
    gate_lines = ["max-diff: 4", "mutants: off", GATE_ANSWER, "fast: " + PASS]

    def commit_files(self, files):
        worker = self.worker()
        for rel, text in files.items():
            target = worker / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        git(["add", *files], worker)
        git(["commit", "--quiet", "-m", "work"], worker)

    def test_brief_exposes_max_diff(self):
        self.assertEqual(self.app.brief(self.job)["gate"]["max_diff"], 4)

    def test_preflight_flags_oversized_and_clears_when_trimmed(self):
        self.commit_files({"src/app.py": "def answer(x=0):\n    value = 42 + x\n    return value\n"})
        fast_out = self.app.gate(self.job, str(self.worker()), full=False)
        self.assertNotIn("preflight", fast_out)

        full_out = self.full_gate()
        self.assertIn("preflight", full_out)
        pre = full_out["preflight"]
        self.assertEqual(pre["outside"], [])
        self.assertEqual(pre["shortcuts"], [])
        self.assertEqual(pre["comments"], [])
        self.assertEqual(pre["diff"], {"added": 3, "removed": 2, "total": 5, "max": 4})

        self.commit_files({"src/app.py": "def answer():\n    a = 20\n    b = 22\n    return a + b\n"})
        exact_out = self.full_gate()
        self.assertNotIn("preflight", exact_out)

        self.commit_files({"src/app.py": "def answer():\n    return 42\n", "other/extra.txt": "outside\n"})
        outside_only = self.full_gate()
        self.assertIn("preflight", outside_only)
        self.assertEqual(outside_only["preflight"]["outside"], ["other/extra.txt"])
        self.assertNotIn("diff", outside_only["preflight"])

    def test_judge_fails_above_limit_and_passes_at_exact_limit(self):
        self.commit_files({"src/app.py": "def answer(x=0):\n    value = 42 + x\n    return value\n"})
        self.full_gate()
        self.send()
        report1 = self.app.judge(self.job)
        self.assertFalse(report1["passed"])
        diff1 = report1["checks"]["diff"]
        self.assertFalse(diff1["passed"])
        self.assertEqual(diff1["added"], 3)
        self.assertEqual(diff1["removed"], 2)
        self.assertEqual(diff1["total"], 5)
        self.assertEqual(diff1["max"], 4)
        self.assertIn("detail", diff1)
        for token in ("5", "3", "2", "4"):
            self.assertIn(token, diff1["detail"])
        ans1 = judge_answer(report1)
        self.assertFalse(ans1["passed"])
        self.assertFalse(ans1["checks"]["diff"]["passed"])
        self.assertEqual(ans1["checks"]["diff"]["failed"], diff1["detail"])

        self.app.verdict(self.job, False, "diff too large", [])

        self.commit_files({"src/app.py": "def answer():\n    a = 20\n    b = 22\n    return a + b\n"})
        self.full_gate()
        self.send()
        report2 = self.app.judge(self.job)
        self.assertTrue(report2["passed"])
        self.assertEqual(
            report2["checks"]["diff"],
            {"passed": True, "max": 4, "added": 3, "removed": 1, "total": 4},
        )
        self.assertNotIn("detail", report2["checks"]["diff"])

    def test_judge_unapplied_patches_marks_diff_not_run(self):
        bad = self.delivery(
            {"src/app.py": "def answer():\n    return 1\n"},
            extra_commit={"src/app.py": "def answer():\n    return 42\n"},
        )
        self.app.deliver(self.job, bad)
        report = self.app.judge(self.job)
        self.assertFalse(report["passed"])
        self.assertFalse(report["checks"]["apply"]["passed"])
        self.assertEqual(
            report["checks"]["diff"],
            {"passed": False, "detail": "not run: the patches did not apply", "max": 4},
        )


if __name__ == "__main__":
    unittest.main()
