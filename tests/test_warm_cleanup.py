import os
import stat
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import JobCase, load_tests


class WarmCleanupTests(JobCase):
    def warm(self, with_files=True):
        warm = self.app.store.job_dir(self.job) / "warm"
        if with_files:
            (warm / "clone" / ".git" / "objects").mkdir(parents=True)
            first = warm / "clone" / ".git" / "objects" / "pack.idx"
            first.write_bytes(b"x" * 5)
            os.chmod(first, stat.S_IREAD)
            (warm / "clone" / "a.txt").write_bytes(b"y" * 7)
        return warm

    def kept(self):
        job_dir = self.app.store.job_dir(self.job)
        for name in ("deliveries", "reports", "logs"):
            (job_dir / name).mkdir(exist_ok=True)
            (job_dir / name / "keep.txt").write_text("k", encoding="utf-8")
        return job_dir

    def assert_kept(self, job_dir):
        for name in ("deliveries", "reports", "logs"):
            self.assertEqual((job_dir / name / "keep.txt").read_text(encoding="utf-8"), "k")
        self.assertTrue((job_dir / "job.json").is_file())

    def pass_job(self):
        self.app.deliver(self.job, self.delivery(self.good_files()))
        self.app.judge(self.job)
        self.app.verdict(self.job, True, "", [])

    def test_pay_removes_the_warm_clone_and_keeps_the_rest(self):
        self.pass_job()
        warm = self.warm()
        job_dir = self.kept()
        payment = self.app.pay(self.job)
        self.assertEqual(payment["freed_bytes"], 12)
        self.assertNotIn("cleanup", payment)
        self.assertEqual(payment["amount"], 10)
        self.assertFalse(warm.exists())
        self.assert_kept(job_dir)
        self.assertEqual(len(self.app.store.load_ledger()["payments"]), 1)

    def test_close_removes_the_warm_clone_and_keeps_the_rest(self):
        warm = self.warm()
        job_dir = self.kept()
        result = self.app.close(self.job, "stop")
        self.assertEqual(result["freed_bytes"], 12)
        self.assertNotIn("cleanup", result)
        self.assertEqual(result["state"], "closed")
        self.assertFalse(warm.exists())
        self.assert_kept(job_dir)

    def test_no_warm_clone_reports_zero(self):
        self.assertEqual(self.app.close(self.job, "stop"), {
            "id": self.job, "title": "answer", "state": "closed", "rounds": 0, "bounty": 10, "freed_bytes": 0})

    def test_pay_without_warm_clone_reports_zero(self):
        self.pass_job()
        self.assertEqual(self.app.pay(self.job)["freed_bytes"], 0)

    def test_failed_removal_on_pay_keeps_the_payment_and_names_the_path(self):
        self.pass_job()
        warm = self.warm()
        with mock.patch("lightjob.merging.remove_tree", return_value=f"cannot remove {warm}: busy") as removal:
            payment = self.app.pay(self.job)
        removal.assert_called_once_with(warm)
        self.assertEqual(payment["cleanup"], f"cannot remove {warm}: busy")
        self.assertEqual(payment["freed_bytes"], 0)
        self.assertEqual(self.app.store.load_job(self.job)["payment"]["amount"], 10)
        self.assertEqual(len(self.app.store.load_ledger()["payments"]), 1)
        self.assertTrue(warm.exists())

    def test_failed_removal_on_close_keeps_the_closing(self):
        warm = self.warm()
        with mock.patch("lightjob.merging.remove_tree", return_value=f"cannot remove {warm}: busy"):
            result = self.app.close(self.job, "stop")
        self.assertEqual(result["cleanup"], f"cannot remove {warm}: busy")
        self.assertEqual(result["freed_bytes"], 0)
        self.assertEqual(self.app.store.load_job(self.job)["closed"]["reason"], "stop")


if __name__ == "__main__":
    unittest.main()
