import sys
import tempfile
import time
import unittest
from pathlib import Path

from lightjob.jobs import Lightjob
from test_lightjob import git
from test_mutants import mutant_spec

ROOT = Path(__file__).resolve().parents[1]
LIMIT_SECONDS = 60
REAL_GATE = ["warm: true", "mutants: 10", "python -m compileall -q lightjob tests",
             "python -m unittest discover -s tests -v"]


class MutantSpeedTests(unittest.TestCase):
    def test_ten_mutants_on_this_repository_with_its_real_gate(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            repo = base / "origin"
            for folder, pattern in (("lightjob", "*.py"), ("tests", "*.py"), ("docs", "*.md")):
                (repo / folder).mkdir(parents=True)
                for path in sorted((ROOT / folder).glob(pattern)):
                    if path.resolve() != Path(__file__).resolve():
                        (repo / folder / path.name).write_bytes(path.read_bytes())
            judge_text = (ROOT / "lightjob" / "judge.py").read_text(encoding="utf-8")
            start = judge_text.index("def glob_regex(pattern):")
            end = judge_text.index("def outside_scope(")
            (repo / "lightjob" / "judge.py").write_text(judge_text[:start] + judge_text[end:], encoding="utf-8")
            (repo / "docs" / "job-speed.md").write_text(
                mutant_spec(REAL_GATE, ("lightjob/**", "tests/**", "docs/**")), encoding="utf-8")
            git(["init", "--quiet"], repo)
            git(["add", "-A"], repo)
            git(["commit", "--quiet", "-m", "base"], repo)
            commit = git(["rev-parse", "HEAD"], repo)
            app = Lightjob(base / "state")
            job = app.post("docs/job-speed.md", str(repo), commit, 1, "speed")["id"]
            worker = base / "worker"
            git(["clone", "--quiet", str(repo), str(worker)], base)
            (worker / "lightjob" / "judge.py").write_text(judge_text, encoding="utf-8")
            git(["commit", "--quiet", "-am", "restore glob_regex"], worker)
            out = base / "delivery"
            git(["format-patch", "--quiet", f"{commit}..HEAD", "-o", str(out / "patches")], worker)
            (out / "notes.md").write_text("# Notes\n", encoding="utf-8")
            app.deliver(job, str(out))
            started = time.monotonic()
            report = app.judge(job)
            total = time.monotonic() - started
            gate = report["checks"]["gate"]
            self.assertTrue(gate["passed"], gate)
            check = report["checks"]["mutants"]
            gate_seconds = sum(command["seconds"] for command in gate["commands"])
            print(f"\nmutants: 10 on this repository with its real gate: made {check['made']}, killed "
                  f"{check['killed']}, survived {check['survived']}, uncovered {check['uncovered']}; mutation "
                  f"check {check['seconds']} s (coverage run {check['coverage']['seconds']} s), gate "
                  f"{gate_seconds:.3f} s, job_judge {total:.3f} s", file=sys.stderr)
            self.assertNotIn("skipped", check)
            self.assertEqual(check["made"], 10)
            self.assertEqual(check["killed"] + check["survived"] + check["uncovered"], 10)
            self.assertLess(check["seconds"], LIMIT_SECONDS)


if __name__ == "__main__":
    unittest.main()
