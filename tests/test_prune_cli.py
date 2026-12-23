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
from test_lightjob import JobCase, ROOT, git, name_owner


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
            ["--clones"],
            ["--prune", "--resume"],
            ["--prune", "--repo", str(self.repo)],
            ["--prune", "--judge-one", "1", "1"],
        ):
            with self.subTest(argv=bad_argv):
                with self.assertRaises(SystemExit) as caught:
                    main(bad_argv, stdout=io.StringIO(), stderr=io.StringIO())
                self.assertEqual(caught.exception.code, 2)

    def make_worker_clone(self, name):
        worker = self.base / name
        git(["clone", "--quiet", str(self.repo), str(worker)], self.base)
        (worker / "src" / "app.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
        (worker / "src" / f"{name}.txt").write_text(f"{name}\n", encoding="utf-8")
        git(["add", "-A"], worker)
        git(["commit", "--quiet", "-m", f"work {name}"], worker)
        return worker

    def finish_job_with_clone(self, job_id, worker, merge=True):
        self.app.gate(job_id, str(worker), full=True)
        self.app.deliver(job_id, clone=str(worker), notes="# Notes\n\n## Deviations\nnone\n")
        self.app.judge(job_id)
        self.app.verdict(job_id, True, "ok", [])
        self.app.pay(job_id)
        if merge:
            name_owner(self.repo)
            self.app.merge(job_id)

    def test_prune_clones_removes_only_clean_merged_worker_clones(self):
        for bad in (1, "yes", None):
            with self.assertRaisesRegex(LightjobError, "clones must be true or false"):
                self.app.prune(clones=bad)

        clean_worker = self.make_worker_clone("w-clean")
        self.finish_job_with_clone(self.job, clean_worker, merge=True)

        dup_job = self.post_extra("dup clone ref")
        self.app.close(dup_job, "closed")
        self.app._record_clone(dup_job, clean_worker, git(["rev-parse", "HEAD"], clean_worker))

        dirty_job = self.post_extra("dirty job")
        dirty_worker = self.make_worker_clone("w-dirty")
        self.finish_job_with_clone(dirty_job, dirty_worker, merge=False)
        job_data = self.app.store.load_job(dirty_job)
        job_data["merge_due"] = False
        self.app.store.save_job(job_data)
        (dirty_worker / "src" / "app.py").write_text("def answer():\n    return 99\n", encoding="utf-8")

        ahead_job = self.post_extra("ahead job")
        ahead_worker = self.make_worker_clone("w-ahead")
        self.finish_job_with_clone(ahead_job, ahead_worker, merge=False)
        job_data = self.app.store.load_job(ahead_job)
        job_data["merge_due"] = False
        self.app.store.save_job(job_data)
        (ahead_worker / "src" / "app.py").write_text("def answer():\n    return 77\n", encoding="utf-8")
        git(["add", "-A"], ahead_worker)
        git(["commit", "--quiet", "-m", "undelivered"], ahead_worker)

        unmerged_job = self.post_extra("unmerged job")
        unmerged_worker = self.make_worker_clone("w-unmerged")
        self.finish_job_with_clone(unmerged_job, unmerged_worker, merge=False)

        repo_job = self.post_extra("repo self ref")
        self.finish_job_with_clone(repo_job, self.make_worker_clone("w-temp"), merge=False)
        job_data = self.app.store.load_job(repo_job)
        job_data["merge_due"] = False
        self.app.store.save_job(job_data)
        self.app._record_clone(repo_job, self.repo, git(["rev-parse", "HEAD"], self.repo))

        dup_paid = self.post_extra("dup paid ref")
        self.finish_job_with_clone(dup_paid, self.make_worker_clone("w-temp2"), merge=False)
        job_data = self.app.store.load_job(dup_paid)
        job_data["merge_due"] = False
        self.app.store.save_job(job_data)
        self.app._record_clone(dup_paid, clean_worker, git(["rev-parse", "HEAD"], clean_worker))

        without_clones = self.app.prune(dry_run=True, clones=False)
        self.assertFalse(any(item["kind"] == "clone" for item in without_clones["pruned"]))

        dry_out, dry_err = io.StringIO(), io.StringIO()
        main(["--dir", str(self.app.store.root), "--prune", "--dry-run", "--clones"], stdout=dry_out, stderr=dry_err)
        self.assertEqual(dry_err.getvalue(), "")
        self.assertIn("would prune", dry_out.getvalue())
        self.assertTrue(clean_worker.is_dir())

        res = self.app.prune(dry_run=False, clones=True)
        clone_items = [item for item in res["pruned"] if item["kind"] == "clone"]
        self.assertEqual([item["path"] for item in clone_items], [str(clean_worker)])
        self.assertFalse(clean_worker.exists())
        self.assertTrue(dirty_worker.is_dir())
        self.assertTrue(ahead_worker.is_dir())
        self.assertTrue(unmerged_worker.is_dir())
        self.assertTrue(self.repo.is_dir())


if __name__ == "__main__":
    unittest.main()
