import os, sys, tempfile, time, unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from lightjob import jobs, store
from lightjob.jobs import Lightjob, read_status
from lightjob.store import LightjobError, Store, write_json
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fast_prune import OwnTime
from test_judge_background import until
from test_lightjob import GATE_ANSWER, ROOT, git, head_of
from test_merge import MergeCase

SHORT = ["lock", "load_job", "save_job", "unlock"]
OTHER = {"src/app.py": "def answer():\n    return 41\n"}
FULL = OSError("disk full")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(self.tmp.name)
        self.root = self.store.root
        self.lock, self.guard = self.root / ".state.lock", self.root / ".state.lock.break"

    def plant(self, path, age):
        path.write_bytes(b"x")
        os.utime(path, (time.time() - age,) * 2)

    def test_r7_e5_a_holder_removes_the_lock_only_while_it_holds_its_random_token(self):
        self.assertEqual((store.LOCK_TIMEOUT_SECONDS, store.LOCK_STALE_SECONDS), (75, 60))
        tokens = []
        for _ in range(2):
            with self.store.lock():
                tokens.append(self.lock.read_bytes())
            self.assertFalse(self.lock.exists())
        self.assertRegex(b" ".join(tokens), rb"^[0-9a-f]{64} [0-9a-f]{64}$")
        self.assertNotEqual(*tokens)
        with self.store.lock():
            self.lock.write_bytes(b"other")
        self.assertEqual(self.lock.read_bytes(), b"other")
        self.lock.unlink()
        with self.store.lock():
            self.lock.unlink()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_r7_a_stale_lock_is_removed_only_under_the_break_file(self):
        self.plant(self.lock, 61)
        self.plant(self.guard, 30)
        with self.assertRaisesRegex(LightjobError, "timed out waiting for lock"), self.store.lock(timeout=0.05):
            self.fail("the lock was taken")
        self.assertIs(store.break_stale(self.lock, 60), False)
        self.assertEqual((self.lock.read_bytes(), self.guard.read_bytes()), (b"x", b"x"))
        self.plant(self.guard, 61)
        with self.store.lock(timeout=30):
            self.assertFalse(self.guard.exists())
        self.plant(self.lock, 61)
        real, held = store.remove, []

        def remove(path):
            held.extend([self.guard.exists()] if path == self.lock else [])
            real(path)
        with mock.patch("lightjob.store.remove", remove), self.store.lock(timeout=0):
            self.assertEqual(held, [True])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_r7_a_lock_that_is_no_longer_stale_under_the_break_file_stays(self):
        self.plant(self.lock, 30)
        self.assertIs(store.break_stale(self.lock, 60), False)
        self.assertEqual(list(self.root.iterdir()), [self.lock])
        os.utime(self.lock, (1000, 1000))
        for now, old in ((1060, False), (1060.5, True)):
            with mock.patch("lightjob.store.time", OwnTime(time=lambda: now)):
                self.assertIs(store.older(self.lock, 60), old)
        self.assertIs(store.older(self.guard, 60), False)

    def test_e1_four_sessions_store_sixty_questions(self):
        self.store.save_job({"id": "1", "payment": None})

        def ask(app):
            for number in range(15):
                app.question("1", f"question {number}?")
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(ask, [Lightjob(self.root) for _ in range(4)]))
        self.assertEqual([q["id"] for q in self.store.load_job("1")["questions"]], [f"q{n}" for n in range(1, 61)])

    def test_r8_a_denied_read_is_retried_as_long_as_a_replace(self):
        self.store.save_job({"id": "1"})
        self.store.save_ledger({"payments": [1]})
        real, clock, denied = store.read_json, [0.0], []

        def read(path):
            if self.root in path.parents and denied.count(path.name) != 2:
                denied.append(path.name)
                raise PermissionError(13, "in use", str(path))
            return real(path)
        own = OwnTime(monotonic=lambda: clock[0], sleep=lambda seconds: clock.append(clock.pop() + seconds))
        with mock.patch("lightjob.store.read_json", read), mock.patch("lightjob.store.time", own):
            self.assertEqual((self.store.load_job("1"), self.store.load_ledger()), ({"id": "1"}, {"payments": [1]}))
            denied += ["job.json", "ledger.json"]
            for load in (lambda: self.store.load_job("1"), self.store.load_ledger):
                clock[0] = 0.0
                self.assertRaises(PermissionError, load)
                self.assertAlmostEqual(clock[0], store.REPLACE_SECONDS)

    def test_r9_a_failed_heartbeat_does_not_end_the_next_ones(self):
        app = Lightjob(self.root)
        app.store.save_job({"id": "1", "deliveries": [{"n": 1}]})
        path, real, failed = app.status_path("1", 1), jobs.update_status, []
        write_json(path, {"started": 1})

        def update(target, **fields):
            if target == path and not failed:
                failed.append(list(fields))
                raise OSError("busy")
            real(target, **fields)
        app.judge = lambda job: until(lambda: "heartbeat" in read_status(path), 20) or {"path": "report"}
        with mock.patch("lightjob.jobs.update_status", update):
            self.assertEqual((app.run_judging("1", 1, 0.01), failed), (0, [["heartbeat"]]))


class JobTests(MergeCase):
    gate_lines = [GATE_ANSWER, "mutants: off", "timeout: 30"]

    def setUp(self):
        super().setUp()
        self.other = Lightjob(self.base / "state")
        self.events = []
        self.folder = self.app.store.job_dir(self.job) / "deliveries"
        for holder, name in ((self.app.store, "load_job"), (self.app.store, "save_job"), (self.app, "check_spec"),
                             (self.app, "warnings"), (self.app, "remove_tree")):
            setattr(holder, name, self.recorded(name, getattr(holder, name)))

    def recorded(self, name, real):
        return lambda *args, **kwargs: (self.events.append(name), real(*args, **kwargs))[1]

    def before_lock(self, act):
        @contextmanager
        def lock():
            act()
            with self.other.store.lock():
                self.events.append("lock")
                try:
                    yield
                finally:
                    self.events.append("unlock")
        self.app.store.lock = lock

    def touch(self):
        job = self.job_json()
        self.other.store.save_job({**job, "touched": job.get("touched", 0) + 1})

    def new_spec(self):
        path = self.repo / "docs" / "spec.md"
        path.write_text(path.read_text(encoding="utf-8").replace("mutants: off", "mutants: off\nmax-rounds: 2"),
                        encoding="utf-8")
        git(["commit", "--quiet", "-am", "spec v2"], self.repo)
        return "docs/spec.md", head_of(self.repo)

    def deliver(self):
        return self.app.deliver(self.job, self.delivery(OTHER))["delivery"]

    def delivered(self):
        return len(self.job_json()["deliveries"]), sorted(p.name for p in self.folder.iterdir())

    def test_r1_r2_a_change_starts_from_the_job_that_the_lock_protects(self):
        self.before_lock(self.touch)
        (self.app.store.job_dir(self.job) / "warm").mkdir()
        steps = [
            (lambda: self.app.question(self.job, "one?"), SHORT),
            (lambda: self.app.question(self.job, "two?"), SHORT),
            (lambda: self.app.answer(self.job, "q1", "yes"), ["load_job", *SHORT]),
            (lambda: self.app.answer(self.job, "q2", "v2", *self.new_spec()),
             ["load_job", "check_spec", "warnings", *SHORT]),
            (lambda: self.app.merge(self.job), ["load_job", *SHORT]),
            (self.deliver, ["load_job", *SHORT]),
            (lambda: self.app.verdict(self.job, False, "no", []), SHORT),
            (lambda: self.app.close(self.job, "wait", paused=True), [*SHORT, "remove_tree"]),
            (lambda: self.app.reopen(self.job), SHORT),
        ]
        for number, (step, events) in enumerate(steps, start=1):
            self.events.clear()
            step()
            self.assertEqual((self.events, self.job_json()["touched"]), (events, number))
        job = self.job_json()
        self.assertEqual([q["answer"]["version"] for q in job["questions"]], [1, 2])
        self.assertEqual([len(job[key]) for key in ("versions", "merges", "deliveries", "verdicts", "reopened")],
                         [2, 1, 2, 2, 1])

    def test_r1_an_answer_is_refused_when_another_session_was_first(self):
        self.app.question(self.job, "one?")
        self.app.question(self.job, "two?")
        spec = self.new_spec()
        self.assertRaisesRegex(LightjobError, "has no question 'q3'", self.app.answer, self.job, "q3", "none", *spec)
        self.assertNotIn("check_spec", self.events)
        self.before_lock(lambda: self.other.answer(self.job, "q1", "first"))
        self.assertRaisesRegex(LightjobError, "already answered", self.app.answer, self.job, "q1", "second", *spec)
        self.before_lock(lambda: self.other.close(self.job, "stop"))
        self.assertRaisesRegex(LightjobError, "is closed: stop", self.app.answer, self.job, "q2", "second", *spec)
        job = self.job_json()
        self.assertEqual((job["questions"][0]["answer"]["text"], job["questions"][1]["answer"], len(job["versions"])),
                         ("first", None, 1))

    def test_r3_a_merge_is_recorded_in_the_job_as_it_is_after_the_merge(self):
        def act():
            self.other.pay(self.job)
            self.other.store.save_job({**self.job_json(), "merges": [{"attempt": 1, "merged": False}]})
        self.before_lock(act)
        merged = self.app.merge(self.job)
        job = self.job_json()
        self.assertEqual((merged["attempt"], [m["attempt"] for m in job["merges"]]), (2, [1, 2]))
        self.assertEqual((merged["merged"], job["merge_due"], job["payment"]["amount"]), (True, False, 10))

    def test_e2_a_question_asked_by_the_merge_commands_is_stored(self):
        self.step(f"import sys; sys.path.insert(0, {str(ROOT)!r}); from lightjob.jobs import Lightjob; "
                  f"Lightjob({str(self.base / 'state')!r}).question({self.job!r}, 'mid merge?')")
        merged = self.app.merge(self.job)
        self.assertTrue(merged["merged"], merged)
        job = self.job_json()
        self.assertEqual([q["text"] for q in job["questions"]], ["mid merge?"])
        self.assertEqual([m["head"] for m in job["merges"]], [merged["head"]])

    def test_r6_e4_a_payment_whose_job_was_not_saved_is_not_paid_twice(self):
        sha = self.job_json()["deliveries"][0]["sha256"]
        others = [{"job": "9", "delivery_sha256": sha}, {"job": self.job, "delivery_sha256": "0" * 64}]
        self.app.store.save_ledger({"payments": others})
        with mock.patch.object(self.app.store, "save_job", side_effect=FULL):
            self.assertRaisesRegex(OSError, "disk full", self.app.pay, self.job)
        self.assertIsNone(self.job_json()["payment"])
        (self.app.store.job_dir(self.job) / "warm").mkdir()
        self.before_lock(lambda: self.other.store.save_job({**self.job_json(), "bounty": 99}))
        self.events.clear()
        payment = self.app.pay(self.job)
        self.assertEqual(self.events, [*SHORT, "remove_tree"])
        self.assertEqual((payment["amount"], payment.pop("freed_bytes")), (10, 0))
        self.assertEqual(self.app.store.load_ledger()["payments"], [*others, payment])
        self.assertEqual(self.job_json()["payment"], payment)

    def test_r4_a_delivery_is_built_beside_its_folder_and_renamed_under_the_lock(self):
        built = []
        self.before_lock(lambda: built.extend(sorted(self.folder.glob(".new-*/*"))))
        rename = self.recorded("rename", jobs.replace_with_retry)
        with mock.patch("lightjob.jobs.replace_with_retry", rename):
            delivery = self.deliver()
        self.assertEqual(self.events, ["load_job", "lock", "load_job", "rename", "save_job", "unlock"])
        self.assertEqual([p.name for p in built], ["delivery.sha256", "delivery.tar", "files"])
        self.assertRegex(built[0].parent.name, r"^\.new-[0-9a-f]{8}$")
        final = self.folder / "2"
        self.assertEqual((delivery["tar"], delivery["files"]), (str(final / "delivery.tar"), str(final / "files")))
        self.assertEqual((final / "delivery.sha256").read_text(encoding="utf-8"),
                         f"{store.sha256_file(delivery['tar'])}  delivery.tar\n")
        self.assertEqual((self.delivered(), self.job_json()["deliveries"][1]), ((2, ["1", "2"]), delivery))

    def test_r1_r4_a_delivery_refused_under_the_lock_leaves_no_folder(self):
        def act():
            self.other.answer(self.job, "q1", "two rounds", *spec)
            self.other.deliver(self.job, self.delivery(OTHER))
        self.app.question(self.job, "one?")
        spec = self.new_spec()
        self.before_lock(act)
        self.assertRaisesRegex(LightjobError, r"reached max-rounds \(2\)", self.deliver)
        self.assertEqual((self.events[-2:], self.delivered()), (["unlock", "remove_tree"], (2, ["1", "2"])))

    def test_r5_an_unrecorded_folder_is_set_aside(self):
        with mock.patch.object(self.app.store, "save_job", side_effect=FULL):
            self.assertRaisesRegex(OSError, "disk full", self.deliver)
        self.assertEqual(self.delivered(), (1, ["1", "2"]))
        (self.folder / "2" / "mark.txt").write_text("lost", encoding="utf-8")
        self.assertEqual(self.deliver()["n"], 2)
        aside = self.delivered()[1][2]
        self.assertRegex(aside, r"^2\.unrecorded-[0-9a-f]{8}$")
        self.assertEqual(list(self.folder.glob("*/mark.txt")), [self.folder / aside / "mark.txt"])

    def test_e3_a_failed_tar_leaves_no_folder_and_no_number(self):
        self.job = self.app.post("docs/spec.md", str(self.repo), self.commit, 1, "second")["id"]
        self.folder = self.app.store.job_dir(self.job) / "deliveries"
        real = jobs.tarfile.open

        def broken(path, mode):
            if self.folder in Path(path).parents:
                raise FULL
            return real(path, mode)
        with mock.patch("lightjob.jobs.tarfile", SimpleNamespace(open=broken)):
            self.assertRaisesRegex(OSError, "disk full", self.deliver)
        self.assertEqual(self.delivered(), (0, []))
        self.assertEqual((self.deliver()["n"], self.delivered()), (1, (1, ["1"])))
