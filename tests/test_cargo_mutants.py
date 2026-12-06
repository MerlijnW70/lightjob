import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from lightjob import cargomutants
from lightjob.judge import parse_spec
from lightjob.store import LightjobError

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_lightjob import FENCE, JobCase, load_tests, make_spec

FAKE_CARGO = "\n".join([
    "import json",
    "import sys",
    "import time",
    "from pathlib import Path",
    "",
    "here = Path(__file__).resolve().parent",
    "config = json.loads((here / 'config.json').read_text(encoding='utf-8'))",
    "calls = here / 'calls.json'",
    "seen = json.loads(calls.read_text(encoding='utf-8')) if calls.exists() else []",
    "seen.append(sys.argv[1:])",
    "calls.write_text(json.dumps(seen), encoding='utf-8')",
    "if sys.argv[1:] == ['mutants', '--version']:",
    "    print(config['version'])",
    "    sys.exit(config.get('version_exit', 0))",
    "args = sys.argv[1:]",
    "out = Path(args[args.index('--output') + 1]) / 'mutants.out'",
    "if config.get('outcomes') is not None:",
    "    out.mkdir(parents=True, exist_ok=True)",
    "    text = config['outcomes'] if isinstance(config['outcomes'], str) else json.dumps(config['outcomes'])",
    "    (out / 'outcomes.json').write_text(text, encoding='utf-8')",
    "print('fake cargo-mutants run', flush=True)",
    "time.sleep(config.get('sleep', 0))",
    "sys.exit(config.get('exit', 0))",
    "",
])

RUST_DIFF = "\n".join([
    "diff --git a/src/lib.rs b/src/lib.rs",
    "new file mode 100644",
    "--- /dev/null",
    "+++ b/src/lib.rs",
    "@@ -0,0 +1,3 @@",
    "+pub fn double(v: i32) -> i32 {",
    "+    v * 2",
    "+}",
    "",
])

TEXT_DIFF = "\n".join([
    "diff --git a/src/notes.txt b/src/notes.txt",
    "--- a/src/notes.txt",
    "+++ b/src/notes.txt",
    "@@ -1 +1 @@",
    "-old lib.rs",
    "+new lib.rs",
    "",
])


def mutant(name, line, file="src/lib.rs"):
    return {"Mutant": {"name": name, "package": "demo", "file": file,
                       "span": {"start": {"line": line, "column": 5}, "end": {"line": line, "column": 9}},
                       "replacement": "0", "genre": "FnValue"}}


def outcomes(*pairs):
    found = [{"scenario": "Baseline", "summary": "Success"}]
    found += [{"scenario": scenario, "summary": summary} for scenario, summary in pairs]
    return {"outcomes": found, "total_mutants": len(pairs), "cargo_mutants_version": "27.1.0"}


MIXED = outcomes(
    (mutant("src/lib.rs:2:5: replace double -> i32 with 0", 2), "MissedMutant"),
    (mutant("src/lib.rs:2:5: replace double -> i32 with 1", 2), "CaughtMutant"),
    (mutant("src/lib.rs:2:7: replace * with + in double", 2), "Timeout"),
    (mutant("src/lib.rs:4:1: replace main with ()", 4, "src/main.rs"), "Unviable"),
    (mutant("src/lib.rs:5:1: replace odd with ()", 5), "Failure"),
)


def spec(*gate_lines):
    return make_spec([*gate_lines, "python -c pass"])


def write_fake(folder, config):
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "fake_cargo.py"
    script.write_text(FAKE_CARGO, encoding="utf-8")
    (folder / "config.json").write_text(json.dumps(config), encoding="utf-8")
    if os.name == "nt":
        (folder / "cargo.cmd").write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        wrapper = folder / "cargo"
        wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        wrapper.chmod(0o755)


class FakeCargoCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.base = Path(self.tmp.name)
        self.fake = self.base / "bin"
        self.clone = self.base / "clone"
        self.clone.mkdir()
        self.work = self.base / "work"
        self.logs = self.base / "logs"

    def tearDown(self):
        self.tmp.cleanup()

    def run_check(self, config, gate_lines=("mutants: cargo",), diff=RUST_DIFF, install=True):
        if install:
            write_fake(self.fake, config)
        else:
            self.fake.mkdir(parents=True, exist_ok=True)
        gate = parse_spec(spec(*gate_lines))
        return cargomutants.cargo_check(self.clone, diff, gate, {"PATH": str(self.fake)}, self.work, self.logs)

    def calls(self):
        path = self.fake / "calls.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


class ArgumentTests(FakeCargoCase):
    def test_exact_arguments_without_mutants_args(self):
        record, items = self.run_check({"version": "cargo-mutants 27.1.0", "outcomes": outcomes()})
        folder = self.work / "cargo-mutants"
        self.assertEqual(self.calls(), [
            ["mutants", "--version"],
            ["mutants", "--in-diff", str(folder / "delivery.diff"), "--no-shuffle", "--output", str(folder / "out")],
        ])
        self.assertEqual((folder / "delivery.diff").read_bytes(), RUST_DIFF.encode("utf-8"))
        self.assertEqual((record["passed"], record["made"], record["version"], record["stopped"]),
                         (True, 0, "27.1.0", False))
        self.assertEqual(items, [])

    def test_exact_arguments_with_mutants_args(self):
        self.run_check({"version": "cargo-mutants 27.1.0", "outcomes": outcomes()},
                       ("mutants: cargo", "mutants-args: --release --test ink"))
        folder = self.work / "cargo-mutants"
        self.assertEqual(self.calls()[1], [
            "mutants", "--in-diff", str(folder / "delivery.diff"), "--no-shuffle", "--output", str(folder / "out"),
            "--", "--release", "--test", "ink",
        ])

    def test_cargo_args_alone(self):
        self.assertEqual(cargomutants.cargo_args("d", "o", []),
                         ["mutants", "--in-diff", "d", "--no-shuffle", "--output", "o"])
        self.assertEqual(cargomutants.cargo_args("d", "o", ["-x"])[-2:], ["--", "-x"])


class OutcomeTests(FakeCargoCase):
    def test_each_summary_is_mapped(self):
        record, items = self.run_check({"version": "cargo-mutants 27.1.0", "outcomes": MIXED, "exit": 2})
        self.assertTrue(record["passed"])
        self.assertNotIn("detail", record)
        self.assertEqual({k: record[k] for k in ("n", "made", "killed", "survived", "unviable", "other", "version",
                                                 "stopped", "exit_code", "budget")},
                         {"n": "cargo", "made": 5, "killed": 2, "survived": 1, "unviable": 1, "other": 1,
                          "version": "27.1.0", "stopped": False, "exit_code": 2, "budget": 600})
        self.assertIsInstance(record["seconds"], float)
        self.assertEqual([(m["file"], m["line"], m["summary"], m["verdict"]) for m in record["mutants"]], [
            ("src/lib.rs", 2, "MissedMutant", "survived"),
            ("src/lib.rs", 2, "CaughtMutant", "killed"),
            ("src/lib.rs", 2, "Timeout", "killed"),
            ("src/main.rs", 4, "Unviable", "unviable"),
            ("src/lib.rs", 5, "Failure", "other"),
        ])
        self.assertEqual(items, [{"kind": "mutant", "file": "src/lib.rs", "line": 2,
                                  "text": "src/lib.rs:2:5: replace double -> i32 with 0", "verdict": "survived"}])
        self.assertIn("fake cargo-mutants run", Path(record["log"]).read_text(encoding="utf-8"))

    def test_a_clean_run_with_exit_zero_passes(self):
        record, items = self.run_check({"version": "cargo-mutants 27.1.0", "outcomes": outcomes(
            (mutant("src/lib.rs:2:5: replace double -> i32 with 0", 2), "CaughtMutant"))})
        self.assertEqual((record["passed"], record["made"], record["killed"], record["exit_code"]), (True, 1, 1, 0))
        self.assertEqual(items, [])

    def test_read_outcomes_skips_entries_that_are_not_mutants(self):
        path = self.base / "outcomes.json"
        path.write_text(json.dumps({"outcomes": ["text", {"scenario": {"Other": {}}, "summary": "x"},
                                                 {"scenario": mutant("m", 3), "summary": "MissedMutant"}]}),
                        encoding="utf-8")
        self.assertEqual(cargomutants.read_outcomes(path), [(mutant("m", 3)["Mutant"], "MissedMutant")])
        path.write_text("[]", encoding="utf-8")
        self.assertIsNone(cargomutants.read_outcomes(path))
        path.write_text('{"outcomes": {}}', encoding="utf-8")
        self.assertIsNone(cargomutants.read_outcomes(path))
        self.assertIsNone(cargomutants.read_outcomes(self.base / "missing.json"))


class FailureTests(FakeCargoCase):
    def assert_failed(self, record, text):
        self.assertFalse(record["passed"])
        self.assertIn(text, record["detail"])
        self.assertEqual(record["made"], 0)

    def test_no_cargo_on_the_path(self):
        record, items = self.run_check({}, install=False)
        self.assert_failed(record, "cargo-mutants is not installed; install it with `cargo install cargo-mutants`")
        self.assertEqual(items, [])

    def test_cargo_without_cargo_mutants(self):
        record, _ = self.run_check({"version": "error: no such command: `mutants`", "version_exit": 101})
        self.assert_failed(record, "`cargo install cargo-mutants`")
        self.assertEqual(self.calls(), [["mutants", "--version"]])

    def test_a_version_line_that_is_not_cargo_mutants(self):
        record, _ = self.run_check({"version": "cargo 1.80.0"})
        self.assert_failed(record, "`cargo install cargo-mutants`")
        record, _ = self.run_check({"version": "cargo-mutants"})
        self.assert_failed(record, "`cargo install cargo-mutants`")

    def test_an_error_before_any_mutant_with_only_the_baseline(self):
        record, items = self.run_check({"version": "cargo-mutants 27.1.0", "outcomes": outcomes(), "exit": 4})
        self.assert_failed(record, "cargo-mutants exited with code 4 before testing any mutant; see ")
        self.assertEqual((record["exit_code"], record["version"]), (4, "27.1.0"))
        self.assertEqual(items, [])

    def test_an_error_before_any_mutant_without_outcomes(self):
        record, _ = self.run_check({"version": "cargo-mutants 27.1.0", "exit": 1})
        self.assert_failed(record, "cargo-mutants exited with code 1 before testing any mutant")

    def test_missing_outcomes(self):
        record, _ = self.run_check({"version": "cargo-mutants 27.1.0"})
        self.assert_failed(record, "cargo-mutants wrote no readable outcomes.json; see ")
        self.assertEqual(record["exit_code"], 0)

    def test_unreadable_outcomes(self):
        record, _ = self.run_check({"version": "cargo-mutants 27.1.0", "outcomes": "{not json"})
        self.assert_failed(record, "cargo-mutants wrote no readable outcomes.json")
        record, _ = self.run_check({"version": "cargo-mutants 27.1.0", "outcomes": '{"outcomes": 5}'})
        self.assert_failed(record, "cargo-mutants wrote no readable outcomes.json")

    def test_an_error_after_mutants_ran_still_passes(self):
        record, _ = self.run_check({"version": "cargo-mutants 27.1.0", "outcomes": MIXED, "exit": 1})
        self.assertTrue(record["passed"])
        self.assertEqual(record["made"], 5)


class NoRustTests(FakeCargoCase):
    def test_a_diff_without_rust_files_runs_nothing(self):
        record, items = self.run_check({"version": "cargo-mutants 27.1.0", "outcomes": MIXED}, diff=TEXT_DIFF)
        self.assertTrue(record["passed"])
        self.assertEqual((record["made"], record["version"]), (0, None))
        self.assertEqual(items, [])
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.work / "cargo-mutants").exists())

    def test_rust_changed(self):
        self.assertTrue(cargomutants.rust_changed("+++ b/src/lib.rs\n"))
        self.assertTrue(cargomutants.rust_changed("--- a/src/lib.rs\n+++ /dev/null\n"))
        self.assertTrue(cargomutants.rust_changed("--- a/src/lib.rs \n"))
        self.assertFalse(cargomutants.rust_changed("+++ b/src/lib.rsx\n"))
        self.assertFalse(cargomutants.rust_changed("+ b/src/lib.rs\n+++ b/a.py\n"))
        self.assertFalse(cargomutants.rust_changed(TEXT_DIFF))


class BudgetTests(FakeCargoCase):
    def test_a_run_over_the_budget_is_stopped_and_keeps_its_outcomes(self):
        started = time.monotonic()
        record, items = self.run_check({"version": "cargo-mutants 27.1.0", "outcomes": MIXED, "sleep": 60},
                                       ("mutants: cargo", "mutants-budget: 2"))
        self.assertLess(time.monotonic() - started, 40)
        self.assertTrue(record["passed"])
        self.assertEqual((record["stopped"], record["exit_code"], record["budget"]), (True, None, 2))
        self.assertGreaterEqual(record["seconds"], 2)
        self.assertEqual((record["made"], record["survived"], record["killed"]), (5, 1, 2))
        self.assertEqual(len(items), 1)
        self.assertIn("[lightjob] stopped after the mutation budget of 2.0 s",
                      Path(record["log"]).read_text(encoding="utf-8"))

    def test_a_run_stopped_before_any_outcome_fails(self):
        record, _ = self.run_check({"version": "cargo-mutants 27.1.0", "sleep": 60},
                                   ("mutants: cargo", "mutants-budget: 1"))
        self.assertFalse(record["passed"])
        self.assertTrue(record["stopped"])
        self.assertIn("no readable outcomes.json", record["detail"])


class ParseTests(unittest.TestCase):
    def test_cargo_and_its_budget(self):
        self.assertEqual(parse_spec(spec("mutants: cargo")).mutants, "cargo")
        self.assertEqual(parse_spec(spec("mutants: cargo")).mutants_budget, 600)
        self.assertEqual(parse_spec(spec("mutants: cargo", "mutants-budget: 3600")).mutants_budget, 3600)
        self.assertEqual(parse_spec(spec("mutants-budget: 1", "mutants: cargo")).mutants_budget, 1)
        self.assertEqual(parse_spec(spec("mutants-budget: 900", "mutants: cargo")).mutants_budget, 900)
        self.assertEqual(parse_spec(spec("mutants: 3")).mutants_budget, 60)
        self.assertEqual(parse_spec(spec("mutants: 3", "mutants-budget: 600")).mutants_budget, 600)
        for lines, line, high in ((("mutants: cargo", "mutants-budget: 3601"), "mutants-budget: 3601", 3600),
                                  (("mutants: cargo", "mutants-budget: 0"), "mutants-budget: 0", 3600),
                                  (("mutants: cargo", "mutants-budget: x"), "mutants-budget: x", 3600),
                                  (("mutants: 3", "mutants-budget: 601"), "mutants-budget: 601", 600),
                                  (("mutants-budget: 900", "mutants: 3"), "mutants-budget: 900", 600),
                                  (("mutants-budget: 900",), "mutants-budget: 900", 600)):
            with self.assertRaises(LightjobError) as caught:
                parse_spec(spec(*lines))
            self.assertIn(f"{line!r} must read mutants-budget: <s> with s from 1 to {high} seconds",
                          str(caught.exception))

    def test_mutants_args(self):
        self.assertEqual(parse_spec(spec("mutants: cargo")).mutants_args, [])
        self.assertEqual(parse_spec(spec("mutants-args: --release --test ink")).mutants_args,
                         ["--release", "--test", "ink"])
        self.assertEqual(parse_spec(spec("mutants-args: -a", "mutants-args: -b")).mutants_args, ["-a", "-b"])
        self.assertEqual(parse_spec(spec("mutants-args: -a")).commands, ["python -c pass"])
        with self.assertRaises(LightjobError) as caught:
            parse_spec(spec("mutants-args:"))
        self.assertIn("'mutants-args:' must give the words to pass after mutants-args:", str(caught.exception))

    def test_a_bad_mutants_value_names_cargo(self):
        with self.assertRaises(LightjobError) as caught:
            parse_spec(spec("mutants: rust"))
        self.assertIn("or mutants: off, or mutants: cargo", str(caught.exception))


LIB = "pub fn double(v: i32) -> i32 {\n    v * 2\n}\n"


class CargoJobTests(JobCase):
    def setUp(self):
        self.fake_root = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.fake = Path(self.fake_root.name)
        write_fake(self.fake, {"version": "cargo-mutants 27.1.0", "outcomes": MIXED, "exit": 2})
        self.gate_lines = ["warm: true", "mutants: cargo", f'"{sys.executable}" -c pass']
        super().setUp()

    def tearDown(self):
        super().tearDown()
        self.fake_root.cleanup()

    def spec_text(self):
        return make_spec(self.gate_lines, [FENCE + "lightjob-env", f"PATH={self.fake}", FENCE, ""])

    def test_the_judge_runs_cargo_mutants_and_lists_survivors(self):
        self.app.deliver(self.job, self.delivery({"src/lib.rs": LIB}))
        report = self.app.judge(self.job)
        self.assertTrue(report["checks"]["gate"]["passed"], report["checks"]["gate"])
        check = report["checks"]["mutants"]
        self.assertEqual((check["passed"], check["made"], check["survived"]), (True, 5, 1))
        work = Path(report["work"])
        diff = (work / "cargo-mutants" / "delivery.diff").read_text(encoding="utf-8")
        self.assertIn("+++ b/src/lib.rs", diff)
        self.assertIn("+    v * 2", diff)
        calls = json.loads((self.fake / "calls.json").read_text(encoding="utf-8"))
        self.assertEqual(calls[-1][:2], ["mutants", "--in-diff"])
        self.assertEqual([i for i in report["open_items"] if i["kind"] == "mutant"],
                         [{"kind": "mutant", "file": "src/lib.rs", "line": 2,
                           "text": "src/lib.rs:2:5: replace double -> i32 with 0", "verdict": "survived",
                           "id": "item-1"}])

    def test_the_brief_shows_cargo(self):
        self.assertEqual(self.app.brief(self.job)["gate"]["mutants"], "cargo")

