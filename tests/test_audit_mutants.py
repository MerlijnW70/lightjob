import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lightjob import cargomutants, mutants, mutharness
from lightjob.judge import GateSpec

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_cargo_mutants import RUST_DIFF, mutant as cargo_mutant, outcomes as cargo_outcomes, write_fake

SMALL_APP = "def smaller(a, b):\n    if a < b:\n        return a\n    return b\n"
SMALL_DIFF = (
    "diff --git a/src/app.py b/src/app.py\n--- /dev/null\n+++ b/src/app.py\n"
    "@@ -0,0 +1,4 @@\n+def smaller(a, b):\n+    if a < b:\n+        return a\n+    return b\n"
)
WEAK_TESTS = (
    "import unittest\nfrom src.app import smaller\n"
    "class T(unittest.TestCase):\n"
    "    def test_gt(self): self.assertEqual(smaller(5, 3), 3)\n"
    "    def test_lt(self): self.assertEqual(smaller(2, 5), 2)\n"
)
STRONG_TESTS = WEAK_TESTS + (
    "    def test_eq(self):\n"
    "        class B:\n"
    "            def __init__(self, v, t): self.v, self.t = v, t\n"
    "            def __lt__(self, o): return self.v < o.v\n"
    "            def __le__(self, o): return self.v <= o.v\n"
    "        self.assertEqual(smaller(B(3, 'a'), B(3, 'b')).t, 'b')\n"
)


class AuditMutantsUnitTests(unittest.TestCase):
    def test_is_test_file_and_context_hash(self):
        for yes in ("tests/h.py", "test/h.py", "pkg/tests/m.py", "src/test_a.py", "src/a_test.py", "src/conftest.py", "test_r.py"):
            self.assertTrue(mutants.is_test_file(yes), yes)
        for no in ("src/app.py", "tests/readme.txt", "tests_extra/app.py"):
            self.assertFalse(mutants.is_test_file(no), no)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "tests").mkdir()
            (root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
            (root / "tests" / "test_a.py").write_text("def test_one(): pass\n", encoding="utf-8")
            base = mutants.test_context(root, "unittest", ["discover", "-s", "tests"])
            self.assertEqual(base, mutants.test_context(root, "unittest", ["discover", "-s", "tests"]))
            self.assertNotEqual(base, mutants.test_context(root, "pytest", ["discover", "-s", "tests"]))
            self.assertNotEqual(base, mutants.test_context(root, "unittest", ["discover", "-s", "tests", "-v"]))
            (root / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
            (root / ".venv" / "tests").mkdir(parents=True)
            (root / ".venv" / "tests" / "test_i.py").write_text("x = 1\n", encoding="utf-8")
            (root / "__pycache__").mkdir()
            (root / "__pycache__" / "test_c.py").write_text("x = 1\n", encoding="utf-8")
            self.assertEqual(base, mutants.test_context(root, "unittest", ["discover", "-s", "tests"]))
            (root / "tests" / "test_a.py").write_text("def test_one(): assert True\n", encoding="utf-8")
            changed = mutants.test_context(root, "unittest", ["discover", "-s", "tests"])
            self.assertNotEqual(base, changed)
            (root / "test_root.py").write_text("def test_r(): pass\n", encoding="utf-8")
            self.assertNotEqual(changed, mutants.test_context(root, "unittest", ["discover", "-s", "tests"]))

    def test_mutant_key_and_load_cache(self):
        m = mutants.Mutant("src/a.py", 2, 2, "compare", 4, "< -> <=", "a < b", "a <= b", "a <= b", "deadbeef")
        self.assertEqual(m.key(), "deadbeef:2:< -> <=")
        self.assertEqual(m.key("ctx"), "deadbeef:2:< -> <=:ctx")
        self.assertEqual(mutants.describe(m, "ctx")["key"], "deadbeef:2:< -> <=:ctx")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "corrupt.json").write_text("{not valid json", encoding="utf-8")
            (base / "list.json").write_text("[1, 2]", encoding="utf-8")
            (base / "valid.json").write_text('{"k": {"verdict": "killed"}}', encoding="utf-8")
            for mod in (mutants, cargomutants):
                self.assertEqual(mod.load_cache(None), {})
                self.assertEqual(mod.load_cache(base / "missing.json"), {})
                self.assertEqual(mod.load_cache(base / "corrupt.json"), {})
                self.assertEqual(mod.load_cache(base / "list.json"), {})
                self.assertEqual(mod.load_cache(base / "valid.json"), {"k": {"verdict": "killed"}})

    def test_resolve_python_merge_coverage_and_corrupt_harness_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with mock.patch.object(Path, "is_file", side_effect=OSError("bad path")):
                self.assertFalse(mutants.safe_is_file(base / "python"))
                for exe in (".venv/Scripts/python", ".venv/Scripts/python.exe", ".venv/Scripts/pytest.exe"):
                    self.assertEqual(mutants.resolve_python(exe, base, {}), sys.executable)
            merged = mutants.merge_coverage(
                [{"tracer": "settrace", "tests": [{"id": "t1", "seconds": 0.25}], "failed": [], "hits": {}}],
                ["t1", "t2"],
            )
            self.assertEqual(merged["tests"], [{"id": "t1", "seconds": 0.25}, {"id": "t2", "seconds": 0.0}])
            (base / "bad.json").write_text("{truncated", encoding="utf-8")
            (base / "good.json").write_text('{"ok": true}', encoding="utf-8")
            self.assertIsNone(mutants.read_outcome(base / "bad.json"))
            self.assertEqual(mutants.read_outcome(base / "good.json"), {"ok": True})
            fake = base / "fake_harness.py"
            fake.write_text("import json, sys\nr = json.loads(open(sys.argv[1]).read())\nopen(r['out'], 'w').write('{bad')\n", encoding="utf-8")
            with mock.patch.object(mutants, "HARNESS", fake):
                ran = mutants.run_harness({"mode": "list", "argv": []}, base / "w", "bad", base, dict(os.environ), 30, base / "l" / "b.log")
            self.assertEqual((ran["exit_code"], ran["timed_out"], ran["outcome"]), (0, False, None))

    def test_write_json_atomic_and_pytest_option_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.json"
            seen = []
            real_replace = os.replace

            def spy(src, dst):
                seen.append((src, dst))
                self.assertEqual(Path(src).parent.resolve(), out.parent.resolve())
                self.assertNotEqual(Path(src).resolve(), out.resolve())
                return real_replace(src, dst)

            with mock.patch.object(mutharness.os, "replace", side_effect=spy):
                mutharness.write_json_atomic(str(out), {"timeout": "t1", "killed": True})
            self.assertEqual((len(seen), seen[0][1]), (1, str(out)))
            self.assertEqual(json.loads(out.read_text(encoding="utf-8")), {"timeout": "t1", "killed": True})
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])
            req, main_out = Path(tmp) / "req.json", Path(tmp) / "main.out.json"
            req.write_text(json.dumps({"mode": "list", "argv": [], "out": str(main_out)}), encoding="utf-8")
            with mock.patch.object(mutharness, "listing", return_value={"tests": ["t1"]}):
                self.assertEqual(mutharness.main(["mutharness.py", str(req)]), 0)
            self.assertEqual(json.loads(main_out.read_text(encoding="utf-8")), {"tests": ["t1"]})
        for argv, want in (
            (["-q", "tests"], ["-q"]),
            (["-o", "addopts=", "tests"], ["-o", "addopts="]),
            (["-o", "addopts="], ["-o", "addopts="]),
            (["-c", "custom.ini", "-o", "addopts=", "tests/test_a.py::test_x"], ["-c", "custom.ini", "-o", "addopts="]),
            (["--override-ini=addopts=", "tests"], ["--override-ini=addopts="]),
            (["-c", "custom.ini", "--", "-target.py"], ["-c", "custom.ini"]),
            (["-o"], ["-o"]),
        ):
            self.assertEqual(mutharness.pytest_option_args(argv), want)


class AuditMutantsIntegrationTests(unittest.TestCase):
    def test_e1_cache_invalidation_and_hits(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            clone = base / "clone"
            (clone / "src").mkdir(parents=True)
            (clone / "tests").mkdir(parents=True)
            (clone / "src" / "app.py").write_text(SMALL_APP, encoding="utf-8")
            (clone / "tests" / "test_app.py").write_text(WEAK_TESTS, encoding="utf-8")
            cache_path = base / "mutants.json"
            gate = GateSpec([], ["python -m unittest discover -s tests"], mutants=10)
            with mock.patch.object(mutants, "time_limit", return_value=10.12345):
                r1, _ = mutants.mutation_check(clone, SMALL_DIFF, gate, {}, base / "w1", base / "l1", cache_path)
            self.assertEqual(r1["mutants"][0]["limit"], 10.123)
            self.assertEqual(({m["operator"]: m["verdict"] for m in r1["mutants"]}["< -> <="], r1["cached"]), ("survived", 0))
            r2, _ = mutants.mutation_check(clone, SMALL_DIFF, gate, {}, base / "w2", base / "l2", cache_path)
            self.assertEqual(r2["cached"], r1["made"])
            (clone / "tests" / "test_app.py").write_text(STRONG_TESTS, encoding="utf-8")
            r3, _ = mutants.mutation_check(clone, SMALL_DIFF, gate, {}, base / "w3", base / "l3", cache_path)
            self.assertEqual(({m["operator"]: m["verdict"] for m in r3["mutants"]}["< -> <="], r3["cached"]), ("killed", 0))
            gate_v = GateSpec([], ["python -m unittest discover -s tests -v"], mutants=10)
            r4, _ = mutants.mutation_check(clone, SMALL_DIFF, gate_v, {}, base / "w4", base / "l4", cache_path)
            self.assertEqual(r4["cached"], 0)

    def test_e2_corrupt_cache_recovery_python_and_cargo(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            clone = base / "clone"
            (clone / "src").mkdir(parents=True)
            (clone / "tests").mkdir(parents=True)
            (clone / "src" / "app.py").write_text(SMALL_APP, encoding="utf-8")
            (clone / "tests" / "test_app.py").write_text(STRONG_TESTS, encoding="utf-8")
            py_cache = base / "py_mutants.json"
            py_cache.write_text("{broken json", encoding="utf-8")
            gate = GateSpec([], ["python -m unittest discover -s tests"], mutants=10)
            rec, _ = mutants.mutation_check(clone, SMALL_DIFF, gate, {}, base / "w1", base / "l1", py_cache)
            self.assertEqual((rec["cached"], len(json.loads(py_cache.read_text(encoding="utf-8")))), (0, rec["made"]))

            fake_bin = base / "bin"
            (clone / "src" / "lib.rs").write_text("pub fn double(v: i32) -> i32 { v * 2 }\n", encoding="utf-8")
            out = cargo_outcomes((cargo_mutant("src/lib.rs:2:5: replace double", 2), "CaughtMutant"))
            write_fake(fake_bin, {"version": "cargo-mutants 27.1.0", "outcomes": out})
            cargo_cache = base / "cargo_mutants.json"
            cargo_cache.write_text("{corrupt", encoding="utf-8")
            c_gate = GateSpec([], ["python -c pass"], mutants="cargo")
            c1, items = cargomutants.cargo_check(clone, RUST_DIFF, c_gate, {"PATH": str(fake_bin)}, base / "cw1", base / "cl1", cache_path=cargo_cache)
            self.assertEqual((c1["passed"], c1["made"], c1["killed"], c1["cached"], items), (True, 1, 1, 0, []))
            self.assertEqual(len(json.loads(cargo_cache.read_text(encoding="utf-8"))), 1)
            c2, _ = cargomutants.cargo_check(clone, RUST_DIFF, c_gate, {"PATH": str(fake_bin)}, base / "cw2", base / "cl2", cache_path=cargo_cache)
            self.assertEqual(c2["cached"], 1)

    def test_e3_parallel_cover_empty_pytest_listing_skips_workers(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            clone = base / "clone"
            (clone / "src").mkdir(parents=True)
            (clone / "tests" / "empty").mkdir(parents=True)
            (clone / "tests" / "other").mkdir(parents=True)
            (clone / "src" / "app.py").write_text(SMALL_APP, encoding="utf-8")
            (clone / "tests" / "empty" / "test_empty.py").write_text("X = 1\n", encoding="utf-8")
            (clone / "tests" / "other" / "test_other.py").write_text("def test_r(): assert True\n", encoding="utf-8")
            logs = base / "logs"
            cover = mutants.parallel_cover(
                ["tests/empty"], [mutants.norm(clone / "src" / "app.py")], "settrace", base / "work",
                clone, dict(os.environ), 30, logs, python=sys.executable, runner="pytest",
            )
            self.assertEqual(cover["groups"], 0)
            self.assertEqual(cover["outcome"], {"tracer": "settrace", "tests": [], "failed": [], "hits": {}})
            self.assertFalse((logs / "mutants" / "cover-1.log").exists())

    def test_e4_pytest_cover_and_run_forward_option_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            clone = base / "clone"
            (clone / "src").mkdir(parents=True)
            (clone / "tests").mkdir(parents=True)
            (clone / "src" / "app.py").write_text("def check(x):\n    return x < 5\n", encoding="utf-8")
            (clone / "pytest.ini").write_text("[pytest]\naddopts = --not-a-real-pytest-flag\n", encoding="utf-8")
            (clone / "custom.ini").write_text("[pytest]\nmarkers =\n    custom_flag_mark: m\naddopts = --strict-markers\n", encoding="utf-8")
            (clone / "tests" / "test_app.py").write_text(
                "import pytest\nfrom src.app import check\n@pytest.mark.custom_flag_mark\n"
                "def test_one():\n    assert check(3) and not check(5)\n"
                "def test_other():\n    assert True\n", encoding="utf-8",
            )
            target = mutants.norm(clone / "src" / "app.py")
            nodeid = "tests/test_app.py::test_one"
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
            for tag, argv in (("o", ["-o", "addopts=", "tests"]), ("c", ["-c", "custom.ini", "tests"])):
                cov = mutants.run_harness({"mode": "cover", "runner": "pytest", "argv": argv, "targets": [target], "tracer": "settrace", "tests": [nodeid]},
                                          base / "w", f"cov-{tag}", clone, env, 30, base / "l" / f"cov-{tag}.log", python=sys.executable)
                self.assertEqual((cov["exit_code"], cov["outcome"]["failed"], [t["id"] for t in cov["outcome"]["tests"]]), (0, [], [nodeid]))
                mut_src = base / f"mut-{tag}.py"
                mut_src.write_text("def check(x):\n    return x <= 5\n", encoding="utf-8")
                ran = mutants.run_harness({"mode": "run", "runner": "pytest", "argv": argv, "tests": [nodeid], "target": target, "source": str(mut_src), "limits": {nodeid: 10.0}},
                                          base / "w", f"run-{tag}", clone, env, 30, base / "l" / f"run-{tag}.log", python=sys.executable)
                self.assertEqual((ran["exit_code"], ran["outcome"]["killed"]), (1, True))
                ok_src = base / f"ok-{tag}.py"
                ok_src.write_text("def check(x):\n    return x < 5\n", encoding="utf-8")
                ran_ok = mutants.run_harness({"mode": "run", "runner": "pytest", "argv": argv, "tests": [nodeid], "target": target, "source": str(ok_src), "limits": {nodeid: 10.0}},
                                             base / "w", f"ok-{tag}", clone, env, 30, base / "l" / f"ok-{tag}.log", python=sys.executable)
                self.assertEqual((ran_ok["exit_code"], ran_ok["outcome"]["killed"]), (0, False))


if __name__ == "__main__":
    unittest.main()
