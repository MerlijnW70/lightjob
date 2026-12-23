import json, os, queue, shutil, stat, sys, tempfile, threading, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from lightjob import merging, server
from lightjob.jobs import Lightjob
from lightjob.store import LightjobError, write_json
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_lightjob


class Own:
    def __init__(self, real, **own):
        self.real, self.own, self.thread = real, own, threading.get_ident()

    def __getattr__(self, name):
        mine = name in self.own and threading.get_ident() == self.thread
        return self.own[name] if mine else getattr(self.real, name)


def own_call(real, own):
    thread = threading.get_ident()
    return lambda *args, **kwargs: (own if threading.get_ident() == thread else real)(*args, **kwargs)


def fake_entry(path, *, is_dir=False, is_file=False, is_link=False, size=0, fail_stat=False):
    def do_stat(*, follow_symlinks=True):
        assert not follow_symlinks
        if fail_stat:
            raise PermissionError("unreadable")
        return SimpleNamespace(st_size=size)

    return SimpleNamespace(
        path=path,
        is_dir=lambda *, follow_symlinks=True: is_dir if (follow_symlinks or not is_link) else False,
        is_file=lambda *, follow_symlinks=True: is_file if (follow_symlinks or not is_link) else False,
        stat=do_stat,
    )


class FastPruneUnitTests(unittest.TestCase):
    def test_long_path_windows_and_posix(self):
        sample = Path("a/b")
        sample_str = str(sample)
        with mock.patch("lightjob.merging.os", Own(os, name="posix")):
            self.assertEqual(merging.long_path(sample), sample_str)
            self.assertEqual(merging.long_path("\\\\server\\share\\x"), "\\\\server\\share\\x")
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sub"
            expected = "\\\\?\\" + os.path.realpath(str(target))
            with mock.patch("lightjob.merging.os", Own(os, name="nt")):
                self.assertEqual(merging.long_path("\\\\?\\C:\\keep"), "\\\\?\\C:\\keep")
                self.assertEqual(merging.long_path("\\\\?\\UNC\\srv\\sh"), "\\\\?\\UNC\\srv\\sh")
                unc = Own(os.path, realpath=lambda raw: "\\\\srv\\share\\sub")
                with mock.patch("lightjob.merging.os", Own(os, name="nt", path=unc)):
                    self.assertEqual(merging.long_path("\\\\srv\\share\\sub"), "\\\\?\\UNC\\srv\\share\\sub")
                self.assertEqual(merging.long_path(target), expected)

    def test_tree_bytes_empty_nested_symlinks_and_unreadable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "empty"
            root.mkdir()
            self.assertEqual((merging.tree_bytes(root), merging.tree_bytes(Path(tmp) / "missing")), (0, 0))
            (root / "a.bin").write_bytes(b"12345")
            sub = root / "nested" / "deep"
            sub.mkdir(parents=True)
            (sub / "b.bin").write_bytes(b"123456789")
            self.assertEqual(merging.tree_bytes(root), 14)
        entries = {
            merging.long_path("root"): [
                fake_entry("root/lf", is_file=True, is_link=True, size=999),
                fake_entry("root/ld", is_dir=True, is_link=True),
                fake_entry("root/bad", is_file=True, fail_stat=True),
                fake_entry("root/ok", is_file=True, size=12),
                fake_entry("root/sub", is_dir=True),
            ],
            "root/sub": [fake_entry("root/sub/in", is_file=True, size=8)],
        }
        scan = lambda p: mock.MagicMock(__enter__=lambda s: iter(entries[p]), __exit__=lambda *a: False)
        with mock.patch("lightjob.merging.os", Own(os, scandir=scan)):
            self.assertEqual(merging.tree_bytes("root"), 20)

    def test_remove_tree_py311_and_non_permission_error(self):
        called = []

        def fake_rmtree(path, **kwargs):
            self.assertEqual(("onerror" in kwargs, "onexc" in kwargs), (True, False))
            kwargs["onerror"](called.append, "ro", (PermissionError, PermissionError("ro"), None))

        chmod_mock = mock.Mock()
        with mock.patch("lightjob.merging.sys", Own(sys, version_info=(3, 11, 9))), \
             mock.patch("lightjob.merging.shutil", Own(shutil, rmtree=fake_rmtree)), \
             mock.patch("lightjob.merging.os", Own(os, chmod=chmod_mock)):
            self.assertIsNone(merging.remove_tree("demo"))
        chmod_mock.assert_called_once_with("ro", stat.S_IWUSR)
        self.assertEqual(called, ["ro"])
        chmod_mock = mock.Mock()
        gone = Own(shutil, rmtree=lambda p, **k: k["onexc"](lambda t: None, "t", FileNotFoundError("gone")))
        with mock.patch("lightjob.merging.shutil", gone), mock.patch("lightjob.merging.os", Own(os, chmod=chmod_mock)):
            self.assertEqual(merging.remove_tree("demo"), "cannot remove demo: gone")
        chmod_mock.assert_not_called()

    def test_prune_budget_validation_early_stop_and_free_warm(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Lightjob(Path(tmp) / "state")
            for job_id, sizes in (("1", {"work": 10, "warm": 20}), ("2", {"work": 30})):
                jd = app.store.job_dir(job_id)
                jd.mkdir(parents=True, exist_ok=True)
                write_json(jd / "job.json", {
                    "id": job_id, "title": "t", "repo": str(jd), "commit": "0" * 40, "bounty": 1,
                    "spec": {"rel": "s.md", "path": str(jd / "s.md"), "sha256": "a", "commit_sha256": "a"},
                    "deliveries": [], "verdicts": [], "payment": None,
                    "closed": {"reason": "done", "closed": "2026-01-01T00:00:00Z"},
                })
                for kind, size in sizes.items():
                    (jd / kind).mkdir(parents=True, exist_ok=True)
                    (jd / kind / "f.bin").write_bytes(b"x" * size)
            for bad in (0, -1, 0.0, True, False, "5", float("nan")):
                with self.assertRaisesRegex(LightjobError, "budget must be a positive number"):
                    app.prune(budget=bad)
            ticks = iter([100.0, 100.5, 105.0])
            with mock.patch("lightjob.jobs.time", Own(time, monotonic=lambda: next(ticks))):
                partial = app.prune(budget=5)
            self.assertEqual((partial["dirs"], partial["bytes"], partial["stopped"], partial["remaining"]), (1, 10, True, 2))
            done = app.prune(budget=60)
            self.assertEqual((done["dirs"], done["bytes"], "stopped" in done, "remaining" in done), (2, 50, False, False))
            warm = app.store.job_dir("3") / "warm"
            warm.mkdir(parents=True)
            (warm / "data.bin").write_bytes(b"abcdef")
            tb_mock = mock.Mock(wraps=merging.tree_bytes)
            with mock.patch("lightjob.jobs.merging", Own(merging, tree_bytes=tb_mock)):
                self.assertEqual(app._free_warm("3"), {"freed_bytes": 6})
            tb_mock.assert_called_once_with(warm)

    def test_call_tool_budget_and_responsive_serve(self):
        self.assertEqual(server.PRUNE_BUDGET, 60)
        app = mock.Mock(store=SimpleNamespace(root=Path("state")))
        app.prune.return_value = {"dry_run": True, "jobs": 0, "dirs": 0, "bytes": 0, "pruned": [], "errors": []}
        server.call_tool(app, "job_prune", {"dry_run": True, "clones": False})
        app.prune.assert_called_once_with(True, False, budget=60)
        app.prune.reset_mock()
        server.prune_text(app, dry_run=True, clones=False)
        app.prune.assert_called_once_with(dry_run=True, clones=False)

        first_started, release_first = threading.Event(), threading.Event()
        order, overlap, in_write = [], [], threading.Lock()
        incoming, received = queue.Queue(), queue.Queue()

        def status(job):
            order.append(job)
            if job == "1":
                first_started.set()
                release_first.wait(5)
            return {"job": job}

        def write(data):
            if not in_write.acquire(blocking=False):
                overlap.append(True)
                in_write.acquire()
            try:
                received.put(json.loads(data.decode("utf-8")))
            finally:
                in_write.release()

        req = lambda obj: (json.dumps(obj) + "\n").encode("utf-8")
        srv = threading.Thread(
            target=server.serve,
            args=(SimpleNamespace(status=status), iter(incoming.get, None), SimpleNamespace(write=write, flush=lambda: None)),
        )
        srv.start()
        incoming.put(b"\n")
        incoming.put(req({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "job_status", "arguments": {"job": "1"}}}))
        self.assertTrue(first_started.wait(2))
        for raw in (
            req({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "job_status", "arguments": {"job": "2"}}}),
            req({"jsonrpc": "2.0", "id": 3, "method": "ping"}),
            req({"jsonrpc": "2.0", "id": 4, "method": "tools/list"}),
            req({"jsonrpc": "2.0", "id": 5, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}),
            b"{bad\n", b"123\n", req({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        ):
            incoming.put(raw)
        fast = [received.get(timeout=2) for _ in range(5)]
        self.assertEqual([m["id"] for m in fast], [3, 4, 5, None, None])
        self.assertEqual((fast[0]["result"], "tools" in fast[1]["result"], fast[2]["result"]["protocolVersion"],
                          fast[3]["error"]["code"], fast[4]["error"]["code"]), ({}, True, "2025-06-18", -32700, -32600))
        self.assertTrue(received.empty())
        incoming.put(None)
        srv.join(timeout=0.05)
        self.assertTrue(srv.is_alive())
        release_first.set()
        srv.join(timeout=2)
        self.assertFalse(srv.is_alive())
        self.assertEqual(([received.get_nowait()["id"], received.get_nowait()["id"]], order, overlap), ([1, 2], ["1", "2"], []))
