import json
import os
import re
import sys
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lightjob.server import TOOL_NAMES, tool_result
from lightjob.store import LightjobError, read_json
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import GATE_ANSWER, JobCase, git, load_tests, name_owner

PASS = "python -c \"pass\""
STAMP = "python -c \"import sys; sys.stdout.write(open('stamp.txt').read())\""
THREE = "python -c \"import sys; sys.stdout.write('three\\n'); sys.exit(3)\""
NOTES = "# Notes\n\nBuilt answer().\n\n## Deviations\n\nnone\n"
GOOD = {"src/app.py": "def answer():\n    return 42\n"}


class CloneCase(JobCase):
    gate_lines = [GATE_ANSWER, "fast: " + PASS]

    def worker(self, name="mine"):
        path = self.base / name
        if not path.exists():
            git(["clone", "--quiet", str(self.repo), str(path)], self.base)
        return path

    def work(self, files=GOOD, name="mine"):
        worker = self.worker(name)
        for rel, text in files.items():
            target = worker / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        git(["add", "-A"], worker)
        git(["commit", "--quiet", "-m", "work"], worker)
        return git(["rev-parse", "HEAD"], worker)

    def full_gate(self, name="mine"):
        return self.app.gate(self.job, str(self.worker(name)), full=True)

    def send(self, notes=NOTES, name="mine"):
        return self.app.deliver(self.job, clone=str(self.worker(name)), notes=notes)

    def refused(self, pattern, notes=NOTES, name="mine"):
        with self.assertRaisesRegex(LightjobError, pattern):
            self.send(notes, name)
        self.assertEqual(self.app.store.load_job(self.job)["deliveries"], [])
        self.assertFalse((self.app.store.job_dir(self.job) / "deliveries").exists())

    def gates(self):
        return self.app.store.job_dir(self.job) / "gates"


class ArgumentTests(CloneCase):
    def test_dir_and_clone_together_are_refused(self):
        with self.assertRaisesRegex(LightjobError, r"^give dir or clone with notes, not both$"):
            self.app.deliver(self.job, self.delivery(GOOD), str(self.worker()), NOTES)
        self.assertEqual(self.app.store.load_job(self.job)["deliveries"], [])

    def test_neither_is_refused(self):
        with self.assertRaisesRegex(LightjobError,
                                    r"^give dir \(the delivery directory\) or clone \(your git clone\) with notes$"):
            self.app.deliver(self.job)

    def test_notes_with_dir_is_refused(self):
        with self.assertRaisesRegex(LightjobError, r"^notes goes with clone; a dir delivery holds its own notes.md$"):
            self.app.deliver(self.job, self.delivery(GOOD), notes=NOTES)
        self.assertEqual(self.app.store.load_job(self.job)["deliveries"], [])

    def test_dir_alone_delivers_as_before(self):
        delivered = self.app.deliver(self.job, self.delivery(GOOD))["delivery"]
        self.assertEqual(delivered["n"], 1)
        self.assertNotIn("clone", delivered)
        self.assertNotIn("head", delivered)

    def test_tool_takes_clone_and_notes(self):
        schema = TOOL_NAMES["job_deliver"]["inputSchema"]
        self.assertEqual(schema["required"], ["job"])
        self.assertEqual(sorted(schema["properties"]), ["clone", "dir", "evidence", "job", "notes"])
        self.work()
        self.full_gate()
        result = tool_result(self.app, {"name": "job_deliver", "arguments": {
            "job": self.job, "clone": str(self.worker()), "notes": NOTES}})
        self.assertFalse(result["isError"], result)
        self.assertEqual(json.loads(result["content"][0]["text"])["delivery"]["n"], 1)
        empty = tool_result(self.app, {"name": "job_deliver", "arguments": {"job": self.job}})
        self.assertTrue(empty["isError"])
        self.assertEqual(empty["content"][0]["text"],
                         "give dir (the delivery directory) or clone (your git clone) with notes")

    def test_tool_passes_dir(self):
        result = tool_result(self.app, {"name": "job_deliver", "arguments": {
            "job": self.job, "dir": self.delivery(GOOD)}})
        self.assertFalse(result["isError"], result)


class CloneDeliveryTests(CloneCase):
    def test_clone_delivery_passes_the_judge(self):
        head = self.work()
        self.full_gate()
        delivered = self.send()["delivery"]
        self.assertEqual(delivered["clone"], str(self.worker().resolve()))
        self.assertEqual(delivered["head"], head)
        self.assertEqual(delivered["version"], 1)
        files = Path(delivered["files"])
        self.assertEqual(sorted(p.relative_to(files).as_posix() for p in files.rglob("*") if p.is_file()),
                         ["gate.log", "notes.md", "patches/0001-work.patch"])
        self.assertEqual((files / "notes.md").read_bytes(), NOTES.encode("utf-8"))
        self.assertEqual((files / "gate.log").read_bytes(), f"$ {GATE_ANSWER}\n[exit code 0]\n".encode("utf-8"))
        with tarfile.open(delivered["tar"]) as tar:
            self.assertEqual(sorted(tar.getnames()), ["gate.log", "notes.md", "patches/0001-work.patch"])
        report = self.app.judge(self.job)
        self.assertTrue(report["passed"], report["checks"])
        self.assertEqual(report["delivery_sha256"], delivered["sha256"])
        self.assertEqual(report["checks"]["scope"]["paths"], ["src/app.py"])

    def test_both_ways_give_the_same_patches_and_notes(self):
        self.work()
        self.work({"src/extra.py": "X = 1\n"})
        self.full_gate()
        by_clone = Path(self.send()["delivery"]["files"])
        out = self.base / "out"
        git(["format-patch", "--quiet", f"{self.commit}..HEAD", "-o", str(out / "patches")], self.worker())
        (out / "notes.md").write_bytes(NOTES.encode("utf-8"))
        (out / "gate.log").write_text("log\n", encoding="utf-8")
        by_dir = Path(self.app.deliver(self.job, str(out))["delivery"]["files"])
        names = sorted(p.name for p in (by_dir / "patches").iterdir())
        self.assertEqual(len(names), 2)
        self.assertEqual(sorted(p.name for p in (by_clone / "patches").iterdir()), names)
        for name in names:
            self.assertEqual((by_clone / "patches" / name).read_bytes(), (by_dir / "patches" / name).read_bytes())
        self.assertEqual((by_clone / "notes.md").read_bytes(), (by_dir / "notes.md").read_bytes())

    def test_patches_start_at_the_current_spec_version(self):
        self.work()
        self.full_gate()
        patches = Path(self.send()["delivery"]["files"]) / "patches"
        self.assertEqual(len(list(patches.iterdir())), 1)
        text = (patches / "0001-work.patch").read_text(encoding="utf-8")
        self.assertIn("-    return 0\n+    return 42\n", text)

    def test_untracked_files_do_not_block(self):
        self.work()
        (self.worker() / "scratch.txt").write_text("mine\n", encoding="utf-8")
        self.full_gate()
        files = Path(self.send()["delivery"]["files"])
        self.assertNotIn("scratch.txt", (files / "patches" / "0001-work.patch").read_text(encoding="utf-8"))

    def test_a_deviations_heading_with_trailing_space_counts(self):
        self.work()
        self.full_gate()
        notes = "Built it.\n## Deviations  \n- R1: none really\n"
        self.assertEqual(self.send(notes)["delivery"]["n"], 1)

    def test_crlf_notes_count(self):
        self.work()
        self.full_gate()
        notes = "Built it.\r\n## Deviations\r\nnone\r\n"
        files = Path(self.send(notes)["delivery"]["files"])
        self.assertEqual((files / "notes.md").read_bytes(), notes.encode("utf-8"))


class RefusalTests(CloneCase):
    def test_nothing_committed(self):
        self.worker()
        self.full_gate()
        self.refused(rf"^clone {repr_path(self.worker())} has nothing committed: HEAD is the base commit "
                     rf"{self.commit}; commit your work, then deliver$")

    def test_uncommitted_tracked_change(self):
        self.work()
        self.full_gate()
        (self.worker() / "src" / "app.py").write_text("def answer():\n    return 41\n", encoding="utf-8")
        self.refused(rf"^clone {repr_path(self.worker())} has uncommitted changes to tracked files: src/app.py; "
                     r"commit or restore them, then deliver$")

    def test_staged_change_counts(self):
        self.work()
        self.full_gate()
        (self.worker() / "README.md").write_text("changed\n", encoding="utf-8")
        git(["add", "README.md"], self.worker())
        self.refused(r"uncommitted changes to tracked files: README.md;")

    def test_at_most_ten_files_are_named(self):
        names = [f"src/f{i:02}.py" for i in range(12)]
        self.work({name: "A = 1\n" for name in names})
        self.full_gate()
        for name in names:
            (self.worker() / name).write_text("A = 2\n", encoding="utf-8")
        self.refused(r"tracked files: " + ", ".join(names[:10]) + r" and 2 more; commit")

    def test_exactly_ten_files_have_no_more(self):
        names = [f"src/f{i:02}.py" for i in range(10)]
        self.work({name: "A = 1\n" for name in names})
        self.full_gate()
        for name in names:
            (self.worker() / name).write_text("A = 2\n", encoding="utf-8")
        self.refused(r"tracked files: " + ", ".join(names) + r"; commit")

    def test_no_full_gate(self):
        self.work()
        head = git(["rev-parse", "HEAD"], self.worker())
        self.refused(rf"^no job_gate with full=true ran on clone {repr_path(self.worker())} at its HEAD {head}; "
                     rf"call job_gate\(job=\"{self.job}\", dir=<your clone>, full=true\), then deliver$")

    def test_fast_gate_does_not_count(self):
        self.work()
        self.assertEqual(self.app.gate(self.job, str(self.worker()))["gate"], "fast")
        self.assertEqual(self.app.gate(self.job, str(self.worker()), full=False)["gate"], "fast")
        self.assertFalse(self.gates().exists())
        self.refused(r"^no job_gate with full=true ran on clone ")

    def test_gate_at_an_older_head_is_not_used(self):
        self.work()
        self.full_gate()
        self.work({"src/extra.py": "X = 1\n"})
        self.refused(r"^no job_gate with full=true ran on clone ")

    def test_gate_on_another_clone_is_not_used(self):
        self.work()
        self.full_gate()
        git(["clone", "--quiet", str(self.worker()), str(self.base / "other")], self.base)
        self.refused(r"^no job_gate with full=true ran on clone ", name="other")

    def test_empty_notes(self):
        self.work()
        self.full_gate()
        for notes in ("", "  \n ", None):
            with self.subTest(notes=notes):
                self.refused(r"^notes is empty; give the text of notes.md: what was built, the gate result "
                             r"and a ## Deviations section$", notes)

    def test_notes_without_the_heading(self):
        self.work()
        self.full_gate()
        for notes in ("# Notes\n\nDeviations: none\n", "### Deviations\nnone\n", "# Deviations\nnone\n",
                      " ## Deviations\nnone\n", "## Deviations here\nnone\n"):
            with self.subTest(notes=notes):
                self.refused(r"^notes has no ## Deviations heading; add one, with none under it if there are "
                             r"none$", notes)

    def test_not_a_clone(self):
        plain = self.base / "plain"
        plain.mkdir()
        self.refused(rf"^clone {repr_path(plain)} is not a git clone of the job's repository ", name="plain")

    def test_a_folder_inside_the_clone_is_refused(self):
        self.work()
        self.full_gate()
        self.refused(rf"^clone {repr_path(self.worker() / 'src')} is not a git clone of the job's repository ",
                     name="mine/src")

    def test_a_repository_without_the_commit_is_refused(self):
        stranger = self.base / "stranger"
        stranger.mkdir()
        git(["init", "--quiet"], stranger)
        self.refused(rf"^clone {repr_path(stranger)} is not a git clone of the job's repository ", name="stranger")

    def test_paid_job_is_refused(self):
        job = self.app.store.load_job(self.job)
        self.app.store.save_job({**job, "payment": {"paid": "x"}})
        with self.assertRaisesRegex(LightjobError, rf"^job {self.job} is paid and closed; post a new job"):
            self.send()


class GateLogCase(CloneCase):
    gate_lines = [GATE_ANSWER, STAMP, THREE, "fast: " + PASS]

    def stamp(self, text):
        (self.worker() / "stamp.txt").write_text(text, encoding="utf-8")

    def expected(self, stamp):
        return (f"$ {GATE_ANSWER}\n[exit code 0]\n$ {STAMP}\n[exit code 0]\n{stamp}$ {THREE}\n[exit code 3]\n"
                f"three{os.linesep}").encode("utf-8")


class GateLogTests(GateLogCase):
    def test_gate_log_holds_every_command_in_order(self):
        self.work()
        self.stamp("one")
        answer = self.full_gate()
        self.assertEqual(answer["gate"], "full")
        self.assertEqual([row[0] for row in answer["commands"]], [0, 0, 3])
        self.assertEqual([len(row) for row in answer["commands"]], [2, 2, 3])
        files = Path(self.send()["delivery"]["files"])
        self.assertEqual((files / "gate.log").read_bytes(), self.expected("one\n"))

    def test_the_latest_run_is_used(self):
        self.work()
        self.stamp("one")
        self.full_gate()
        self.stamp("two\n")
        self.full_gate()
        files = Path(self.send()["delivery"]["files"])
        self.assertEqual((files / "gate.log").read_bytes(), self.expected("two" + os.linesep))

    def test_the_latest_run_at_the_current_head_is_used(self):
        first = self.work()
        self.stamp("old")
        self.full_gate()
        self.work({"src/extra.py": "X = 1\n"})
        self.stamp("new")
        self.full_gate()
        git(["reset", "--quiet", "--hard", first], self.worker())
        delivered = self.send()["delivery"]
        self.assertEqual(delivered["head"], first)
        self.assertEqual((Path(delivered["files"]) / "gate.log").read_bytes(), self.expected("old\n"))

    def test_runs_are_kept_in_the_job_store(self):
        head = self.work()
        self.stamp("one")
        before = datetime.now(timezone.utc) - timedelta(seconds=2)
        self.full_gate()
        after = datetime.now(timezone.utc) + timedelta(seconds=2)
        self.assertEqual(sorted(p.name for p in self.gates().iterdir()), ["1"])
        run = read_json(self.gates() / "1" / "run.json")
        self.assertEqual(sorted(run), ["clone", "commands", "head", "time"])
        self.assertEqual(run["clone"], str(self.worker().resolve()))
        self.assertEqual(run["head"], head)
        self.assertTrue(before <= datetime.fromisoformat(run["time"]) <= after, run["time"])
        self.assertEqual([c["command"] for c in run["commands"]], [GATE_ANSWER, STAMP, THREE])
        self.assertEqual([c["exit_code"] for c in run["commands"]], [0, 0, 3])
        for number, row in enumerate(run["commands"]):
            self.assertEqual(sorted(row), ["command", "exit_code", "log", "seconds"])
            self.assertGreater(row["seconds"], 0)
            self.assertEqual(Path(row["log"]), self.gates() / "1" / f"{number}.log")
        self.assertEqual(Path(run["commands"][1]["log"]).read_text(encoding="utf-8"), "one")

    def test_interrupted_runs_and_other_names_are_skipped(self):
        self.work()
        self.stamp("one")
        self.full_gate()
        (self.gates() / "notes").mkdir()
        (self.gates() / "5").mkdir()
        files = Path(self.send()["delivery"]["files"])
        self.assertEqual((files / "gate.log").read_bytes(), self.expected("one\n"))
        self.stamp("two")
        self.full_gate()
        self.assertTrue((self.gates() / "6" / "run.json").is_file())
        self.work({"src/extra.py": "X = 1\n"})
        self.full_gate()
        self.assertEqual(sorted(p.name for p in self.gates().iterdir()), ["1", "5", "6", "7", "notes"])

    def test_binary_file_delivers_judges_and_merges_and_preserves_autocrlf(self):
        from lightjob import judge as lj_judge
        git(["config", "--local", "core.autocrlf", "false"], self.repo)
        spec_path = self.repo / "specs" / "bin.md"
        spec_path.parent.mkdir(parents=True, exist_ok=True)
        spec_path.write_text(
            "# Binary\n\n## Requirements\n\nR1: Add binary data.\n\n## Edge cases\n\nE1: Null bytes survive.\n\n```lightjob-scope\nsrc/data.bin\n```\n\n```lightjob-gate\npython -c \"assert open('src/data.bin','rb').read() == b'\\x00\\x01\\xff\\xfe'\"\nmutants: off\n```\n",
            encoding="utf-8",
        )
        git(["add", "-A"], self.repo)
        git(["commit", "--quiet", "-m", "add bin spec"], self.repo)
        base = git(["rev-parse", "HEAD"], self.repo)
        jid = self.app.post(repo=str(self.repo), commit=base, spec="specs/bin.md", bounty=10, title="Binary job")["id"]
        worker = self.base / "bin-worker"
        lj_judge.fresh_clone(str(self.repo), base, worker)
        self.assertEqual(git(["config", "--local", "--get", "core.autocrlf"], worker), "false")
        (worker / "src" / "data.bin").write_bytes(b"\x00\x01\xff\xfe")
        git(["add", "-A"], worker)
        git(["commit", "--quiet", "-m", "add binary"], worker)
        self.app.gate(jid, str(worker), full=True)
        self.app.deliver(jid, clone=str(worker), notes="# Notes\n\nAdded binary.\n\n## Deviations\n\nnone\n")
        report = self.app.judge(jid)
        self.assertTrue(report["passed"], report)
        self.app.verdict(jid, True, "ok", [])
        self.app.pay(jid)
        name_owner(self.repo)
        merged = self.app.merge(jid)
        self.assertTrue(merged["merged"], merged)
        self.assertEqual((self.repo / "src" / "data.bin").read_bytes(), b"\x00\x01\xff\xfe")


class BriefTests(CloneCase):
    def test_brief_gives_the_clone_way_first(self):
        brief = self.app.brief(self.job)
        deliver = brief["deliver"]
        self.assertEqual(list(deliver), ["clone", "directory", "patches", "call", "text"])
        patches = f"git format-patch {self.commit}..HEAD"
        self.assertEqual(deliver["clone"], {
            "call": {"tool": "job_deliver", "arguments": {
                "job": self.job, "clone": "<your clone>",
                "notes": "<notes.md: what was built, the gate result and a ## Deviations section>"}},
            "needs": "your work committed, no uncommitted change to a tracked file, and job_gate with full=true "
                     "run on the clone at its HEAD",
            "writes": {"patches/": patches, "notes.md": "notes", "gate.log": "the logs of that job_gate run"},
        })
        self.assertEqual(deliver["call"], {"tool": "job_deliver",
                                           "arguments": {"job": self.job, "dir": "<the delivery directory>"}})
        self.assertEqual(deliver["text"], (
            f"Build on commit {self.commit}. Deliver from your clone: commit your work, call "
            f"job_gate(job=\"{self.job}\", dir=<your clone>, full=true) at that HEAD, then call "
            f"job_deliver(job=\"{self.job}\", clone=<your clone>, notes=<notes.md text with a ## Deviations "
            f"section>); lightjob writes patches/ from {patches}, notes.md and gate.log. Or make a directory "
            f"holding patches/ from {patches}, notes.md and gate.log, then call "
            f"job_deliver(job=\"{self.job}\", dir=<that directory>). Final message: the delivery sha256, the "
            "gate result, the deviations. Nothing else."))


def repr_path(path):
    return re.escape(str(Path(path).resolve()))
