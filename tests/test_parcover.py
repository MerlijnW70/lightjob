import os
import sys
import tempfile
import unittest
from pathlib import Path

from lightjob import judge, mutants
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import ROOT, git, load_tests
from test_mutants import APP, APP_TESTS

REFS_OLD = "def deviation_refs(line):\n    return list(dict.fromkeys(ITEM_REF.findall(line)))\n"
REFS_NEW = "def deviation_refs(line):\n    refs = ITEM_REF.findall(line)\n    return list(dict.fromkeys(refs))\n"
THREE_TESTS = APP_TESTS + "\n".join([
    "",
    "    def test_last(self):",
    "        self.assertEqual(answer(), 41)",
    "",
])


def outcome(tracer, hits, tests, failed=()):
    return {"tracer": tracer, "hits": hits, "tests": [{"id": i, "seconds": s} for i, s in tests],
            "failed": list(failed)}


class GroupTests(unittest.TestCase):
    def test_ids_are_dealt_round_robin(self):
        self.assertEqual(mutants.cover_groups(list("abcde"), 2), [["a", "c", "e"], ["b", "d"]])
        self.assertEqual(mutants.cover_groups(list("abc"), 3), [["a"], ["b"], ["c"]])

    def test_fewer_tests_than_processes_gives_one_test_each(self):
        self.assertEqual(mutants.cover_groups(["a", "b"], 32), [["a"], ["b"]])

    def test_no_tests_gives_one_empty_group(self):
        self.assertEqual(mutants.cover_groups([], 8), [[]])

    def test_merge_joins_hits_keeps_id_order_and_own_times(self):
        first = outcome("monitoring", {"p": {"10": ["a"], "2": ["<import>", "a"]}}, [("a", 0.5), ("c", 0.25)],
                        ["c", "loading the tests failed"])
        second = outcome("monitoring", {"p": {"2": ["<import>", "b"]}, "q": {"1": ["b"]}}, [("b", 2.0)],
                         ["loading the tests failed"])
        merged = mutants.merge_coverage([first, second], ["a", "b", "c"])
        self.assertEqual(merged, {
            "tracer": "monitoring",
            "tests": [{"id": "a", "seconds": 0.5}, {"id": "b", "seconds": 2.0}, {"id": "c", "seconds": 0.25}],
            "failed": ["c", "loading the tests failed"],
            "hits": {"p": {"2": ["<import>", "a", "b"], "10": ["a"]}, "q": {"1": ["b"]}},
        })
        self.assertEqual(list(merged["hits"]["p"]), ["2", "10"])


class ParallelEqualsSequentialTests(unittest.TestCase):
    def fixture(self, base, tests):
        (base / "src").mkdir()
        (base / "tests").mkdir()
        (base / "src" / "app.py").write_text(APP, encoding="utf-8")
        (base / "tests" / "test_app.py").write_text(tests, encoding="utf-8")
        return [mutants.norm(base / "src" / "app.py")]

    def test_merged_coverage_equals_a_sequential_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            targets = self.fixture(base, APP_TESTS)
            argv = ["discover", "-s", "tests"]
            alone = mutants.run_harness({"mode": "cover", "argv": argv, "targets": targets, "tracer": "auto"},
                                        base / "work", "alone", base, dict(os.environ), 60, base / "alone.log")
            split = mutants.parallel_cover(argv, targets, "auto", base / "work", base, dict(os.environ), 60,
                                           base / "logs")
            self.assertEqual(split["groups"], 2)
            self.assertFalse(split["timed_out"])
            self.assertEqual(split["exit_code"], 0)
            self.assertEqual(split["outcome"]["hits"], alone["outcome"]["hits"])
            self.assertEqual([t["id"] for t in split["outcome"]["tests"]], [t["id"] for t in alone["outcome"]["tests"]])
            self.assertEqual(split["outcome"]["failed"], [])
            self.assertEqual(split["outcome"]["tracer"], alone["outcome"]["tracer"])
            self.assertTrue(all(t["seconds"] < 5 for t in split["outcome"]["tests"]))
            self.assertTrue((base / "logs" / "mutants" / "cover-2.log").is_file())
            self.assertGreaterEqual(split["seconds"], 0)

    def test_a_failing_test_in_a_later_group_is_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            targets = self.fixture(base, THREE_TESTS)
            split = mutants.parallel_cover(["discover", "-s", "tests"], targets, "auto", base / "work", base,
                                           dict(os.environ), 60, base / "logs")
            self.assertEqual(split["groups"], min(3, os.cpu_count()))
            self.assertEqual(split["outcome"]["failed"], ["test_app.AppTests.test_last"])

    def test_a_collection_that_cannot_run_gives_no_outcome(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            split = mutants.parallel_cover(["discover", "-s", "missing"], [], "auto", base / "work", base,
                                           dict(os.environ), 60, base / "logs")
            self.assertIsNone(split["outcome"])
            self.assertEqual(split["groups"], 0)


class RepositoryBudgetTests(unittest.TestCase):
    start_first = True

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
