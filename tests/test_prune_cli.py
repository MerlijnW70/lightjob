import io
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lightjob.jobs import Lightjob
from lightjob.server import main, prune_text
from lightjob.store import LightjobError
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import JobCase, ROOT


def populate(path, size):
    path.mkdir(parents=True, exist_ok=True)
    target = path / "blob.bin"
    target.write_bytes(b"x" * size)
    return target


class PruneTests(JobCase):
    def post_extra(self, title):
        return self.app.post("docs/spec.md", str(self.repo), self.commit, 10, title)["id"]

    def test_prune_removes_paid_and_closed_work_only_and_preserves_history(self):
        paid_id = self.job
        self.app.deliver(paid_id, self.delivery(self.good_files()))
        self.app.judge(paid_id)
        self.app.verdict(paid_id, True, "ok", [])
        self.app.pay(paid_id)
        paid_dir = self.app.store.job_dir(paid_id)
        populate(paid_dir / "warm" / "clone", 120)
        ro_file = populate(paid_dir / "work" / "readonly", 80)
        os.chmod(ro_file, stat.S_IREAD)

        closed_id = self.post_extra("closed job")
        self.app.close(closed_id, "done")
        closed_dir = self.app.store.job_dir(closed_id)
        populate(closed_dir / "work" / "1-abc", 50)

        paused_id = self.post_extra("paused job")
        self.app.close(paused_id, "later", paused=True)
        paused_dir = self.app.store.job_dir(paused_id)
        populate(paused_dir / "work" / "1-paused", 60)

        open_id = self.post_extra("open job")
        open_dir = self.app.store.job_dir(open_id)
        populate(open_dir / "work" / "1-open", 70)

        failed_id = self.post_extra("failed job")
        self.app.deliver(failed_id, self.delivery(self.good_files()))
        self.app.judge(failed_id)
        self.app.verdict(failed_id, False, "needs fix", [])
        failed_dir = self.app.store.job_dir(failed_id)
        self.assertTrue((failed_dir / "work").is_dir())

        dry = self.app.prune(dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["jobs"], 2)
        self.assertEqual(dry["dirs"], 3)
        self.assertGreaterEqual(dry["bytes"], 250)
        self.assertEqual(dry["errors"], [])
        self.assertTrue((paid_dir / "work").is_dir())
        self.assertTrue((paid_dir / "warm").is_dir())
        self.assertTrue((closed_dir / "work").is_dir())

        real = self.app.prune(dry_run=False)
        self.assertFalse(real["dry_run"])
        self.assertEqual(real["jobs"], 2)
        self.assertEqual(real["dirs"], 3)
        self.assertEqual(real["bytes"], dry["bytes"])
        self.assertEqual(real["errors"], [])
        self.assertFalse((paid_dir / "work").exists())
        self.assertFalse((paid_dir / "warm").exists())
        self.assertFalse((closed_dir / "work").exists())

        self.assertTrue((paid_dir / "job.json").is_file())
        self.assertTrue((paid_dir / "reports" / "1.json").is_file())
        self.assertTrue((paid_dir / "deliveries" / "1" / "delivery.tar").is_file())
        self.assertTrue((paid_dir / "logs" / "1").is_dir())
        self.assertTrue(self.app.store.ledger_path.is_file())

        self.assertTrue((paused_dir / "work").is_dir())
        self.assertTrue((open_dir / "work").is_dir())
        self.assertTrue((failed_dir / "work").is_dir())

        again = self.app.prune()
        self.assertEqual(again, {"dry_run": False, "jobs": 0, "dirs": 0, "bytes": 0, "pruned": [], "errors": []})

    def test_non_boolean_dry_run_is_refused(self):
        for bad in (1, 0, "true", None):
            with self.assertRaisesRegex(LightjobError, "dry_run must be true or false"):
                self.app.prune(dry_run=bad)

    def test_missing_state_dir_returns_zero_and_creates_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does-not-exist"
            app = Lightjob(missing)
            result = app.prune()
            self.assertEqual(result, {"dry_run": False, "jobs": 0, "dirs": 0, "bytes": 0, "pruned": [], "errors": []})
            self.assertFalse(missing.exists())
            text, had_errors = prune_text(app, dry_run=False)
            self.assertFalse(had_errors)
            self.assertEqual(text, f"lightjob: nothing to prune (state {app.store.root}).\n")
            self.assertFalse(missing.exists())

    def test_removal_error_is_reported_and_cli_exits_one(self):
        self.app.close(self.job, "done")
        work = self.app.store.job_dir(self.job) / "work"
        populate(work / "1-err", 40)
        with mock.patch.object(Lightjob, "remove_tree", return_value="locked"):
            result = self.app.prune()
            self.assertEqual(result["dirs"], 0)
            self.assertEqual(result["jobs"], 0)
            self.assertEqual(result["bytes"], 0)
            self.assertEqual(result["pruned"], [])
            self.assertEqual(result["errors"], [{"job": self.job, "path": str(work), "error": "locked"}])

            out, err = io.StringIO(), io.StringIO()
            with self.assertRaises(SystemExit) as caught:
                main(["--dir", str(self.app.store.root), "--prune"], stdout=out, stderr=err)
            self.assertEqual(caught.exception.code, 1)
            self.assertEqual(err.getvalue(), "")
            self.assertIn(f"error {self.job} {work}: locked", out.getvalue())

    def test_cli_dry_run_prune_and_flag_validation(self):
        self.app.close(self.job, "done")
        work = self.app.store.job_dir(self.job) / "work"
        populate(work / "1-cli", 123)

        out, err = io.StringIO(), io.StringIO()
        main(["--dir", str(self.app.store.root), "--prune", "--dry-run"], stdout=out, stderr=err)
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(
            out.getvalue(),
            f"lightjob: would prune 1 dir(s) across 1 job(s), 123 bytes (state {self.app.store.root}).\n",
        )
        self.assertTrue(work.is_dir())

        proc = subprocess.run(
            [sys.executable, "-m", "lightjob", "--dir", str(self.app.store.root), "--prune"],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        self.assertEqual(
            proc.stdout,
            f"lightjob: pruned 1 dir(s) across 1 job(s), 123 bytes (state {self.app.store.root}).\n",
        )
        self.assertFalse(work.exists())

        out2, err2 = io.StringIO(), io.StringIO()
        main(["--dir", str(self.app.store.root), "--prune"], stdout=out2, stderr=err2)
        self.assertEqual(err2.getvalue(), "")
        self.assertEqual(out2.getvalue(), f"lightjob: nothing to prune (state {self.app.store.root}).\n")

        for bad_argv in (
            ["--dry-run"],
            ["--prune", "--resume"],
            ["--prune", "--repo", str(self.repo)],
            ["--prune", "--judge-one", "1", "1"],
        ):
            with self.subTest(argv=bad_argv):
                with self.assertRaises(SystemExit) as caught:
                    main(bad_argv, stdout=io.StringIO(), stderr=io.StringIO())
                self.assertEqual(caught.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
