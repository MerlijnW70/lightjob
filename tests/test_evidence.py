import base64
import hashlib
import io
import json
import shutil
import struct
import sys
import tarfile
import tempfile
import unittest
import zlib
from pathlib import Path

from lightjob.judge import EVIDENCE_LIMIT, evidence_check, parse_evidence
from lightjob.server import evidence_images, judge_answer, tool_result
from lightjob.store import LightjobError, read_json
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import FENCE, GATE_ANSWER, JobCase, git, load_tests, make_spec

DROP = "the drop is round, not a diamond"
LOG = "the run log: every step"
BLOCK = [FENCE + "lightjob-evidence", f"shots/drop.png: {DROP}", f"log.txt: {LOG}", FENCE, ""]
SEEN = "I see a round dark drop with a soft edge"


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


PNG = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
       + chunk(b"IDAT", zlib.compress(b"\x00\x00")) + chunk(b"IEND", b"") + bytes(range(256)) + b"\r\n\x00\r")


def evidence_spec(lines):
    return make_spec([GATE_ANSWER], [FENCE + "lightjob-evidence", *lines, FENCE, ""])


class ParseEvidenceTests(unittest.TestCase):
    def test_no_block_gives_none(self):
        self.assertIsNone(parse_evidence(make_spec([GATE_ANSWER])))

    def test_items_split_at_the_first_colon_space(self):
        items = parse_evidence(evidence_spec(["shots/a.png: drops: round, not diamonds", "  b.gif :  a gif  ",
                                              "a..b/..c.png: dots inside a name"]))
        self.assertEqual(items, [{"file": "shots/a.png", "text": "drops: round, not diamonds"},
                                 {"file": "b.gif", "text": "a gif"},
                                 {"file": "a..b/..c.png", "text": "dots inside a name"}])

    def test_an_empty_block_is_refused_naming_the_block(self):
        with self.assertRaisesRegex(LightjobError, "^the ```lightjob-evidence block holds no item; "):
            parse_evidence(evidence_spec([]))

    def test_malformed_lines_are_refused_naming_the_line(self):
        for line in ("a.png", "a.png:", "a.png:x", ": shows x", "a.png:  "):
            with self.assertRaises(LightjobError) as raised:
                parse_evidence(evidence_spec(["ok.png: fine", line]))
            self.assertEqual(str(raised.exception), f"the ```lightjob-evidence line {line.strip()!r} is malformed; "
                                                    "write <path>: <what it must show>")

    def test_paths_that_leave_evidence_are_refused_naming_the_line(self):
        leaving = ["../x.png", "a/../x.png", "a\\..\\x.png", ".\\..\\x.png", "./../x.png", "a/.."]
        absolute = ["/x", "\\x", "C:\\x", "C:x", "c:/x", "\\\\host\\x"]
        for path, fault in [(p, "leaves evidence/") for p in leaving] + [(p, "is absolute") for p in absolute]:
            line = f"{path}: shows x"
            with self.assertRaises(LightjobError) as raised:
                parse_evidence(evidence_spec(["ok.png: fine", line]))
            self.assertEqual(str(raised.exception), f"the ```lightjob-evidence line {line!r} {fault}: its path "
                                                    "must stay inside the delivery's evidence/ directory")

    def test_a_path_listed_twice_is_refused_naming_the_line(self):
        with self.assertRaises(LightjobError) as raised:
            parse_evidence(evidence_spec(["a.png: one", "b.png: two", "a.png: again"]))
        self.assertEqual(str(raised.exception), "the ```lightjob-evidence line 'a.png: again' lists a.png twice")


def make_tar(path, members):
    with tarfile.open(path, "w") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


class EvidenceCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.base = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_present_files_pass_and_become_items(self):
        tar = self.base / "d.tar"
        make_tar(tar, {"evidence/shots/drop.png": PNG, "evidence/edge.bin": b"\x01" * EVIDENCE_LIMIT,
                       "notes.md": b"# Notes\n"})
        items = [{"file": "shots/drop.png", "text": DROP}, {"file": "edge.bin", "text": "a file at the limit"}]
        check, found = evidence_check(tar, items, self.base / "files")
        edge = hashlib.sha256(b"\x01" * EVIDENCE_LIMIT).hexdigest()
        self.assertEqual(check, {"passed": True, "detail": "2 evidence file(s) present", "files": [
            {"file": "shots/drop.png", "size": len(PNG), "sha256": hashlib.sha256(PNG).hexdigest()},
            {"file": "edge.bin", "size": EVIDENCE_LIMIT, "sha256": edge}]})
        self.assertEqual(found, [
            {"kind": "evidence", "file": "shots/drop.png", "text": DROP, "sha256": hashlib.sha256(PNG).hexdigest(),
             "path": str(self.base / "files" / "evidence" / "shots" / "drop.png")},
            {"kind": "evidence", "file": "edge.bin", "text": "a file at the limit", "sha256": edge,
             "path": str(self.base / "files" / "evidence" / "edge.bin")}])

    def test_missing_empty_and_too_big_files_fail_naming_each(self):
        tar = self.base / "d.tar"
        big = b"\x02" * (EVIDENCE_LIMIT + 1)
        make_tar(tar, {"evidence/Case.png": PNG, "evidence/empty.txt": b"", "evidence/big.bin": big,
                       "drop.png": PNG, "evidence/ok.txt": b"ok"})
        items = [{"file": "case.png", "text": "a"}, {"file": "empty.txt", "text": "b"},
                 {"file": "big.bin", "text": "c"}, {"file": "drop.png", "text": "d"}, {"file": "ok.txt", "text": "e"}]
        check, found = evidence_check(tar, items, self.base)
        self.assertFalse(check["passed"])
        self.assertEqual(check["detail"], "case.png is missing; empty.txt is empty; big.bin is over 20971520 bytes; "
                                          "drop.png is missing")
        self.assertEqual(check["files"][:3], [
            {"file": "case.png", "fault": "missing"},
            {"file": "empty.txt", "size": 0, "sha256": hashlib.sha256(b"").hexdigest(), "fault": "empty"},
            {"file": "big.bin", "size": EVIDENCE_LIMIT + 1, "sha256": hashlib.sha256(big).hexdigest(),
             "fault": "over 20971520 bytes"}])
        self.assertEqual([i["file"] for i in found], ["empty.txt", "big.bin", "ok.txt"])
        self.assertEqual(EVIDENCE_LIMIT, 20 * 1024 * 1024)


class ImageTests(unittest.TestCase):
    def test_png_jpg_and_gif_become_image_content(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            rows = []
            for name in ("a.png", "b.JPG", "c.jpeg", "d.gif", "e.txt", "f.webp"):
                path = Path(tmp) / name
                path.write_bytes(name.encode("ascii") + PNG)
                rows.append({"id": name, "file": "x/" + name, "sha256": "", "path": str(path)})
            images = evidence_images({"evidence": rows})
        self.assertEqual([i["mimeType"] for i in images], ["image/png", "image/jpeg", "image/jpeg", "image/gif"])
        self.assertEqual({i["type"] for i in images}, {"image"})
        self.assertEqual(base64.b64decode(images[1]["data"]), b"b.JPG" + PNG)
        self.assertEqual(evidence_images({"passed": True}), [])


class EvidenceCase(JobCase):
    def spec_text(self):
        return make_spec(self.gate_lines, BLOCK)

    def with_evidence(self, source, files):
        target = self.base / f"delivery-{self.rounds}"
        shutil.copytree(source, target)
        for name, data in files.items():
            path = target / "evidence" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return str(target)

    def judged(self, files, source=None):
        self.app.deliver(self.job, self.with_evidence(source or self.delivery(self.good_files()), files))
        return self.app.judge(self.job)

    def call(self, name, **arguments):
        return tool_result(self.app, {"name": name, "arguments": {"job": self.job, **arguments}})


class EvidenceJudgeTests(EvidenceCase):
    def test_a_binary_png_becomes_an_item_and_image_content(self):
        delivered = self.app.deliver(self.job, self.with_evidence(self.delivery(self.good_files()),
                                                                  {"shots/drop.png": PNG, "log.txt": b"run\n"}))
        result = self.call("job_judge")
        self.assertFalse(result["isError"])
        answer = json.loads(result["content"][0]["text"])
        report = read_json(answer["report"])
        digest = hashlib.sha256(PNG).hexdigest()
        self.assertTrue(report["passed"])
        self.assertEqual(report["checks"]["evidence"]["files"][0], {"file": "shots/drop.png", "size": len(PNG),
                                                                     "sha256": digest})
        items = [i for i in report["open_items"] if i["kind"] == "evidence"]
        self.assertEqual([(i["file"], i["text"]) for i in items], [("shots/drop.png", DROP), ("log.txt", LOG)])
        self.assertEqual(items[0]["sha256"], digest)
        stored = Path(delivered["delivery"]["files"]) / "evidence" / "shots" / "drop.png"
        self.assertEqual(Path(items[0]["path"]), stored)
        self.assertTrue(Path(items[0]["path"]).is_absolute())
        self.assertEqual(stored.read_bytes(), PNG)
        with tarfile.open(delivered["delivery"]["tar"]) as tar:
            self.assertEqual(tar.extractfile("evidence/shots/drop.png").read(), PNG)
        self.assertEqual(answer["checks"]["evidence"], {"passed": True})
        self.assertEqual(answer["evidence"], [{"id": i["id"], "file": i["file"], "sha256": i["sha256"],
                                               "path": i["path"]} for i in items])
        self.assertEqual([r[1:5] for r in answer["open_items"]], [["evidence", "shots/drop.png", None, DROP],
                                                                  ["evidence", "log.txt", None, LOG]])
        self.assertEqual(result["content"][1:], [{"type": "image", "data": base64.b64encode(PNG).decode("ascii"),
                                                  "mimeType": "image/png"}])

    def test_a_missing_file_fails_the_check_and_blocks_a_pass(self):
        report = self.judged({"shots/drop.png": PNG})
        self.assertFalse(report["passed"])
        self.assertTrue(report["checks"]["gate"]["passed"])
        self.assertEqual(report["checks"]["evidence"]["detail"], "log.txt is missing")
        self.assertEqual(judge_answer({**report, "path": "r"})["checks"]["evidence"],
                         {"passed": False, "failed": "log.txt is missing"})
        answers = [{"id": i["id"], "accept": True, "why": SEEN} for i in report["open_items"]]
        with self.assertRaisesRegex(LightjobError, "^a pass is refused: the evidence check\\(s\\) failed; "):
            self.app.verdict(self.job, True, "", answers)
        self.assertEqual(self.app.store.load_job(self.job)["verdicts"], [])
        self.assertFalse(self.app.verdict(self.job, False, "log.txt is missing", answers)["verdict"]["pass"])

    def test_the_check_runs_when_the_patches_do_not_apply(self):
        broken = self.delivery({"src/app.py": "def answer():\n    return 7\n"},
                               extra_commit={"src/app.py": "def answer():\n    return 42\n"})
        report = self.judged({"shots/drop.png": PNG, "log.txt": b"x"}, broken)
        self.assertFalse(report["checks"]["apply"]["passed"])
        self.assertTrue(report["checks"]["evidence"]["passed"])
        self.assertEqual([i["file"] for i in report["open_items"]], ["shots/drop.png", "log.txt"])


class EvidenceVerdictTests(EvidenceCase):
    def items(self):
        report = self.judged({"shots/drop.png": PNG, "log.txt": b"run\n"})
        return [i["id"] for i in report["open_items"]]

    def test_short_or_copied_accepting_answers_are_refused_naming_the_item(self):
        drop, log = self.items()
        cases = [(drop, why) for why in ("x" * 19, DROP, DROP.upper(), "  " + DROP + "  ")] + [(log, LOG)]
        for target, why in cases:
            answers = [{"id": i, "accept": True, "why": why if i == target else SEEN} for i in (drop, log)]
            with self.assertRaises(LightjobError) as raised:
                self.app.verdict(self.job, True, "", answers)
            name = "shots/drop.png" if target == drop else "log.txt"
            self.assertEqual(str(raised.exception), f"answer {target}: accepting the evidence {name} needs a why of "
                             "at least 20 characters that says what the file shows, not the line's description")
        with self.assertRaisesRegex(LightjobError, f"^answer {drop}: accepting the evidence"):
            self.app.verdict(self.job, False, "bad", [{"id": drop, "accept": True, "why": "short"}])
        self.assertEqual(self.app.store.load_job(self.job)["verdicts"], [])
        answers = [{"id": drop, "accept": True, "why": "y" * 20}, {"id": log, "accept": True, "why": DROP}]
        self.assertTrue(self.app.verdict(self.job, True, "", answers)["verdict"]["pass"])

    def test_rejecting_answers_keep_the_old_rule(self):
        drop, log = self.items()
        with self.assertRaisesRegex(LightjobError, f"^answer {drop}: why must be a non-empty string$"):
            self.app.verdict(self.job, False, "no", [{"id": drop, "accept": False, "why": " "}])
        record = self.app.verdict(self.job, False, "the drop is a diamond",
                                  [{"id": drop, "accept": False, "why": DROP}, {"id": log, "accept": False,
                                                                               "why": "no"}])["verdict"]
        self.assertFalse(record["pass"])

    def test_unanswered_evidence_items_block_a_pass(self):
        drop, log = self.items()
        with self.assertRaisesRegex(LightjobError, f"^a pass is refused: open items without an answer: {log}$"):
            self.app.verdict(self.job, True, "", [{"id": drop, "accept": True, "why": SEEN}])


class EvidenceBriefTests(EvidenceCase):
    def test_brief_shows_the_evidence_and_where_it_goes(self):
        brief = self.app.brief(self.job)
        self.assertEqual(brief["evidence"], {"directory": "evidence/", "files": [
            {"file": "shots/drop.png", "text": DROP}, {"file": "log.txt", "text": LOG}]})
        self.assertEqual(list(brief)[list(brief).index("env") + 1], "evidence")
        self.assertEqual(sorted(brief["deliver"]["directory"]), ["evidence/", "gate.log", "notes.md", "patches/"])
        self.assertIn("notes.md, gate.log and evidence/ with shots/drop.png, log.txt, then call job_deliver",
                      brief["deliver"]["text"])
        answer = json.loads(self.call("job_brief")["content"][0]["text"])
        self.assertEqual(answer["evidence"], brief["evidence"])

    def test_brief_without_the_block_has_no_evidence(self):
        brief = self.app.brief(self.job)
        other = self.app.store.load_job(self.job)
        self.assertIn("evidence", brief)
        plain = JobCase.spec_text(self)
        (self.repo / "docs" / "plain.md").write_text(plain, encoding="utf-8")
        git(["add", "-A"], self.repo)
        git(["commit", "--quiet", "-m", "plain"], self.repo)
        job = self.app.post("docs/plain.md", other["repo"], git(["rev-parse", "HEAD"], self.repo), 1, "plain")["id"]
        brief = self.app.brief(job)
        self.assertNotIn("evidence", brief)
        self.assertIn("notes.md and gate.log, then call", brief["deliver"]["text"])


class EvidencePostTests(EvidenceCase):
    def post(self, lines):
        (self.repo / "docs" / "other.md").write_text(evidence_spec(lines), encoding="utf-8")
        git(["add", "-A"], self.repo)
        git(["commit", "--quiet", "-m", "other"], self.repo)
        return self.app.post("docs/other.md", str(self.repo), git(["rev-parse", "HEAD"], self.repo), 1, "other")

    def test_post_refuses_a_bad_evidence_block(self):
        with self.assertRaisesRegex(LightjobError, "^the ```lightjob-evidence block holds no item"):
            self.post([])
        with self.assertRaisesRegex(LightjobError, r"^the ```lightjob-evidence line '\.\./x\.png: up' leaves"):
            self.post(["../x.png: up"])
        with self.assertRaisesRegex(LightjobError, "lists a.png twice"):
            self.post(["a.png: one", "a.png: two"])
        self.assertEqual(self.app.status()["jobs"], [self.app.summary(self.app.store.load_job(self.job))])
        self.assertEqual(self.post(["a.png: one"])["title"], "other")


class OldReportTests(JobCase):
    def test_reports_and_items_without_evidence_keep_their_keys(self):
        notes = "# Notes\n\n## Deviations\n\nR1: early\n"
        self.app.deliver(self.job, self.delivery(self.good_files(), notes=notes))
        report = self.app.judge(self.job)
        self.assertNotIn("evidence", report["checks"])
        self.assertNotIn("evidence", judge_answer(report))
        self.assertEqual([(i["file"], i["text"]) for i in report["open_items"]], [("notes.md", "R1: early")])
        result = tool_result(self.app, {"name": "job_status", "arguments": {"job": self.job}})
        self.assertEqual(len(result["content"]), 1)
        self.assertTrue(self.app.verdict(self.job, True, "", [{"id": "item-1", "accept": True, "why": "ok"}])
                        ["verdict"]["pass"])


if __name__ == "__main__":
    unittest.main()
