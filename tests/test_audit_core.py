import contextlib
import os
import signal
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from lightjob import judge, mutants, server
from lightjob.store import LightjobError, Store, read_json, write_json

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_deliver_clone import PASS, CloneCase
from test_lightjob import FENCE, GATE_ANSWER, JobCase, make_spec, name_owner


class VerdictAndFastSkipTests(CloneCase):
    gate_lines = ["max-diff: 2", "mutants: 5", GATE_ANSWER, "fast: " + PASS]

    def test_verdict_refuses_failed_diff_and_failed_mutants(self):
        self.work({"src/app.py": "def answer():\n    a = 1\n    b = 41\n    return a + b\n"})
        self.full_gate()
        self.send()
        report = self.app.judge(self.job)
        self.assertFalse(report["checks"]["diff"]["passed"])
        with self.assertRaisesRegex(LightjobError, "diff"):
            self.app.verdict(self.job, True, "", [])
        report_path = self.app.store.report_path(self.job, 1)
        data = read_json(report_path)
        data["checks"]["diff"]["passed"] = True
        data["checks"]["mutants"] = {"passed": False, "detail": "failed"}
        write_json(report_path, data)
        with self.assertRaisesRegex(LightjobError, "mutants"):
            self.app.verdict(self.job, True, "", [])

    def test_fast_skip_mutants_when_scope_fails(self):
        self.work({"src/app.py": "def answer():\n    return 42\n", "other/extra.txt": "outside\n"})
        self.full_gate()
        self.send()
        with mock.patch("lightjob.mutants.mutation_check") as patched:
            report = self.app.judge(self.job)
        patched.assert_not_called()
        self.assertFalse(report["checks"]["scope"]["passed"])
        self.assertTrue(report["checks"]["gate"]["passed"])
        self.assertEqual(report["checks"]["mutants"], {"passed": True, "skipped": "scope or gate failed", "n": 5, "made": 0})


class CargoFastSkipTests(JobCase):
    def spec_text(self):
        return make_spec(["mutants: cargo", "python -c \"import sys; sys.exit(1)\""])

    def test_fast_skip_cargo_mutants_when_gate_fails(self):
        self.app.deliver(self.job, self.delivery({"src/app.py": "def answer():\n    return 42\n"}))
        with mock.patch("lightjob.cargomutants.cargo_check") as patched:
            report = self.app.judge(self.job)
        patched.assert_not_called()
        self.assertEqual(report["checks"]["mutants"], {"passed": True, "skipped": "scope or gate failed", "n": "cargo", "made": 0})


class AuditCloneTests(CloneCase):
    gate_lines = ["mutants: off", GATE_ANSWER, "fast: " + PASS]

    @staticmethod
    def _symlink_ctx(target, link, is_dir=False):
        try:
            os.symlink(target, link, target_is_directory=is_dir)
            return contextlib.nullcontext()
        except OSError:
            link.mkdir() if is_dir else link.write_text("x\n", encoding="utf-8")
            orig = Path.is_symlink
            return mock.patch.object(Path, "is_symlink", lambda p: p.name == link.name or orig(p))

    def test_symlink_rejected_in_deliver_dir_and_evidence(self):
        secret, secret_dir = self.base / "secret.txt", self.base / "secret_dir"
        secret.write_text("secret\n", encoding="utf-8")
        secret_dir.mkdir()
        for target, name, is_dir in ((secret, "leak.txt", False), (secret_dir, "leak_dir", True)):
            d = Path(self.delivery({"src/app.py": "def answer():\n    return 42\n"}))
            with self._symlink_ctx(target, d / name, is_dir=is_dir):
                with self.assertRaisesRegex(LightjobError, "symlink"):
                    self.app.deliver(self.job, str(d))
        self.work({"src/app.py": "def answer():\n    return 42\n"})
        self.full_gate()
        ev = self.base / "ev"
        ev.mkdir()
        with self._symlink_ctx(secret, ev / "shot.png"):
            with self.assertRaisesRegex(LightjobError, "symlink"):
                self.app.deliver(self.job, clone=str(self.worker()), notes="Ok.\n\n## Deviations\nnone\n", evidence=str(ev))
        self.assertFalse((self.app.store.job_dir(self.job) / "deliveries" / "1").exists())

    def test_store_lock_and_locked_operations(self):
        store = Store(self.base / "lock_state")
        lock_file = store.root / ".state.lock"
        with store.lock():
            self.assertTrue(lock_file.exists())
        self.assertFalse(lock_file.exists())
        with self.assertRaises(RuntimeError):
            with store.lock("custom"):
                self.assertTrue((store.root / ".custom.lock").exists())
                raise RuntimeError("boom")
        self.assertFalse((store.root / ".custom.lock").exists())
        lock_file.write_bytes(b"")
        recent = time.time() - 59
        os.utime(lock_file, (recent, recent))
        with self.assertRaisesRegex(LightjobError, "timed out waiting for lock"):
            with store.lock(timeout=0.05):
                pass
        old = time.time() - 60.5
        os.utime(lock_file, (old, old))
        with store.lock(timeout=0.05):
            self.assertTrue(lock_file.exists())
        lock_file.write_bytes(b"")
        t = threading.Thread(target=lambda: (time.sleep(0.05), lock_file.unlink(missing_ok=True)))
        t.start()
        with store.lock(timeout=1.0):
            self.assertTrue(lock_file.exists())
        t.join()

        calls = []
        orig = self.app.store.lock
        with mock.patch.object(self.app.store, "lock", side_effect=lambda *a, **k: (calls.append(1), orig(*a, **k))[1]):
            f1, f2 = self.app._gate_folder(self.job), self.app._gate_folder(self.job)
            self.assertEqual((f1.is_dir(), f2.is_dir(), f1.name, f2.name), (True, True, "1", "2"))
            self.work({"src/app.py": "def answer():\n    return 42\n"})
            self.full_gate()
            self.send()
            self.app.judge(self.job)
            self.app.verdict(self.job, True, "", [])
            before_pay = len(calls)
            self.app.pay(self.job)
            self.assertGreater(len(calls), before_pay)
            before_post = len(calls)
            spec_rel = self.app.store.load_job(self.job)["spec"]["rel"]
            self.app.post(spec_rel, str(self.repo), self.commit, 5, "Second")
            self.assertGreater(len(calls), before_post)

    def test_judge_start_and_missing_started_field(self):
        self.work({"src/app.py": "def answer():\n    return 42\n"})
        self.full_gate()
        self.send()
        status_path = self.app.status_path(self.job, 1)
        seen = {}
        with mock.patch.object(self.app, "_spawn", side_effect=lambda c, l: (seen.setdefault("before", read_json(status_path)), mock.Mock(pid=43210))[1]):
            started = self.app.judge_start(self.job)
        self.assertIn("started", seen["before"])
        self.assertNotIn("pid", seen["before"])
        self.assertEqual(read_json(status_path), {"started": started["started"], "pid": 43210})
        status_path.unlink()
        with mock.patch.object(self.app, "_spawn", side_effect=OSError("fail")):
            with self.assertRaises(OSError):
                self.app.judge_start(self.job)
        self.assertFalse(status_path.exists())
        write_json(status_path, {"heartbeat": time.time()})
        job = self.app.store.load_job(self.job)
        self.assertIsInstance(self.app.judging(job)["seconds"], float)
        self.assertEqual(self.app.judge_wait(self.job, 0)["state"], "judging")
        self.assertIsInstance(self.app.resume_judging(job)["seconds"], float)
        self.assertEqual(self.app.next_action(job, "delivered")["tool"], "job_judge")

    def test_prune_clones_keeps_clone_referenced_by_unfinished_jobs(self):
        self.work({"src/app.py": "def answer():\n    return 42\n"})
        shared = self.worker()
        def finish(jid, merge):
            self.app.gate(jid, str(shared), full=True)
            self.app.deliver(jid, clone=str(shared), notes="Done.\n\n## Deviations\nnone\n")
            self.app.judge(jid)
            self.app.verdict(jid, True, "", [])
            self.app.pay(jid)
            if merge:
                name_owner(self.repo)
                self.app.merge(jid)
        finish(self.job, True)
        spec_rel = self.app.store.load_job(self.job)["spec"]["rel"]
        j_open = self.app.post(spec_rel, str(self.repo), self.commit, 5, "Open")["id"]
        self.app._record_clone(j_open, shared, self.commit)
        self.assertFalse(any(p["kind"] == "clone" for p in self.app.prune(clones=True)["pruned"]))
        self.app.close(j_open, "hold", paused=True)
        self.assertFalse(any(p["kind"] == "clone" for p in self.app.prune(clones=True)["pruned"]))
        self.app.reopen(j_open)
        self.app.close(j_open, "done", paused=False)
        j_unmerged = self.app.post(spec_rel, str(self.repo), self.commit, 5, "Unmerged")["id"]
        finish(j_unmerged, False)
        self.assertFalse(any(p["kind"] == "clone" for p in self.app.prune(clones=True)["pruned"]))
        self.assertTrue(shared.is_dir())
        data = self.app.store.load_job(j_unmerged)
        data["merge_due"] = False
        self.app.store.save_job(data)
        self.assertTrue(any(p["kind"] == "clone" for p in self.app.prune(clones=True)["pruned"]))
        self.assertFalse(shared.exists())


class JudgeAndServerRobustnessTests(unittest.TestCase):
    def test_parse_evidence_and_evidence_images(self):
        spec = "\n".join([FENCE + "lightjob-evidence", r"sub\shot.png: shows window", FENCE])
        self.assertEqual(judge.parse_evidence(spec), [{"file": "sub/shot.png", "text": "shows window"}])
        dup = "\n".join([FENCE + "lightjob-evidence", "sub/shot.png: a", r"sub\shot.png: b", FENCE])
        with self.assertRaisesRegex(LightjobError, "twice"):
            judge.parse_evidence(dup)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            empty, big, ok = root / "e.png", root / "b.png", root / "ok.png"
            empty.write_bytes(b"")
            big.write_bytes(b"abcd")
            ok.write_bytes(b"\x89PNG")
            self.assertEqual(server.evidence_images({"evidence": [{"file": "m.png", "path": str(root / "m.png")}]}), [])
            with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("should not read")):
                self.assertEqual(server.evidence_images({"evidence": [{"file": "e.png", "path": str(empty)}]}), [])
                with mock.patch.object(Path, "stat", return_value=mock.Mock(st_size=judge.EVIDENCE_LIMIT + 1, st_mode=0o100644)):
                    self.assertEqual(server.evidence_images({"evidence": [{"file": "b.png", "path": str(big)}]}), [])
            self.assertEqual(server.evidence_images({"evidence": [{"file": "ok.png", "path": str(ok)}]})[0]["mimeType"], "image/png")
            with mock.patch.object(Path, "stat", return_value=mock.Mock(st_size=judge.EVIDENCE_LIMIT, st_mode=0o100644)):
                self.assertEqual(len(server.evidence_images({"evidence": [{"file": "ok.png", "path": str(ok)}]})), 1)

    def test_handle_kill_tree_repeat_cleanup_and_diff_stats(self):
        for bad in ([], "x", 0, False, 123):
            self.assertEqual(server.handle(None, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": bad})["error"],
                             {"code": -32602, "message": "invalid params"})
        self.assertEqual(server.handle(None, {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": None})["result"]["protocolVersion"], server.PROTOCOL_VERSIONS[0])
        self.assertEqual(server.handle(None, {"jsonrpc": "2.0", "id": 3, "method": "initialize", "params": {"protocolVersion": server.PROTOCOL_VERSIONS[-1]}})["result"]["protocolVersion"], server.PROTOCOL_VERSIONS[-1])
        with mock.patch.object(os, "name", "posix"), mock.patch.object(signal, "SIGKILL", 9, create=True), \
             mock.patch.object(os, "killpg", side_effect=ProcessLookupError, create=True) as kp:
            judge.kill_tree(mock.Mock(pid=99999))
        kp.assert_called_once()
        p1, p2 = mock.Mock(), mock.Mock()
        p1.kill.side_effect = p1.wait.side_effect = p1.stdin.close.side_effect = OSError("dead")
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(judge.repeat_check("python -c \"pass\"", tmp, 10, 2, 0, Path(tmp), {}, started=[p1, p2])["passed"])
        for proc in (p1, p2):
            proc.kill.assert_called_once()
            proc.wait.assert_called_once()
            proc.stdin.close.assert_called_once()
        diff = "\n".join(["--- a/q.sql", "+++ b/q.sql", "@@ -1,2 +1,2 @@", "--- comment", "+++ x", " SELECT 1;",
                          "--- a/o.sql", "+++ b/o.sql", "@@ -1 +1 @@", "--- old", "+++ new"])
        self.assertEqual(judge.diff_stats(diff), {"added": 2, "removed": 2, "total": 4})

    def test_resolve_python_normalizes_backslashes_on_posix(self):
        with tempfile.TemporaryDirectory() as tmp:
            clone = Path(tmp)
            py = clone / ".venv" / "Scripts" / "python.exe"
            py.parent.mkdir(parents=True)
            py.write_bytes(b"")
            expected = str(py.resolve())
            self.assertEqual(mutants.resolve_python(r".venv\Scripts\pytest.exe", clone, {}), expected)
            self.assertEqual(mutants.resolve_python(r".venv\Scripts\python.exe", clone, {}), expected)
            seen = []
            path_cls = type(clone)

            def track_path(arg):
                seen.append(arg)
                return path_cls(arg)

            with mock.patch("lightjob.mutants.os.name", "posix"), \
                 mock.patch("lightjob.mutants.Path", side_effect=track_path):
                self.assertEqual(mutants.resolve_python(r".venv\Scripts\pytest.exe", clone, {}), expected)
            self.assertEqual(seen[0], ".venv/Scripts/pytest.exe")
            seen.clear()
            with mock.patch("lightjob.mutants.os.name", "nt"), \
                 mock.patch("lightjob.mutants.Path", side_effect=track_path):
                mutants.resolve_python(r".venv\Scripts\pytest.exe", clone, {})
            self.assertEqual(seen[0], r".venv\Scripts\pytest.exe")


if __name__ == "__main__":
    unittest.main()
