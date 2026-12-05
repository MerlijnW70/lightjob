import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from lightjob import judge, mutants
from test_lightjob import git

REFS_OLD = "def deviation_refs(line):\n    return list(dict.fromkeys(ITEM_REF.findall(line)))\n"
REFS_NEW = "def deviation_refs(line):\n    refs = ITEM_REF.findall(line)\n    return list(dict.fromkeys(refs))\n"


class RepositoryBudgetTests(unittest.TestCase):
    def test_three_mutants_run_within_the_budget_on_this_repository(self):
        commit = git(["log", "-1", "--format=%H", "--", "docs/spec-parcov.md"], ROOT)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            clone = base / "clone"
            git(["clone", "--quiet", "--shared", "--no-checkout", str(ROOT), str(clone)], base)
            git(["checkout", "--quiet", commit], clone)
            source = clone / "lightjob" / "judge.py"
            text = source.read_text(encoding="utf-8")
            self.assertIn(REFS_OLD, text)
            source.write_text(text.replace(REFS_OLD, REFS_NEW), encoding="utf-8")
            diff = judge.git(["diff", judge.DIFF_CONTEXT, "--no-color", "--no-ext-diff", "--no-renames",
                              "--src-prefix=a/", "--dst-prefix=b/", commit], cwd=clone).stdout
            gate = judge.parse_spec(judge.git(["show", f"{commit}:docs/spec-parcov.md"], cwd=clone).stdout)
            record, items = mutants.mutation_check(clone, diff, gate, {}, base / "work", base / "logs", None)
            print(f"\ncoverage run wall time {record['coverage']['seconds']} s in {record['coverage']['groups']} "
                  f"processes for {record['coverage']['tests']} tests; mutation check {record['seconds']} s")
            self.assertEqual((gate.mutants, gate.mutants_budget), (3, 60))
            self.assertEqual((record["made"], record["not_run"]), (3, 0))
            self.assertEqual(record["coverage"]["groups"], min(os.cpu_count(), record["coverage"]["tests"]))
            self.assertEqual(record["killed"] + record["survived"] + record["uncovered"], 3, record["coverage"])
            self.assertLess(record["seconds"], 60)
