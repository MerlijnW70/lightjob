import json
import unittest
from types import SimpleNamespace

from lightjob.server import STATUS_LIMIT, STATUS_LIMIT_MAX, TOOL_NAMES, call_tool, dumps, status_answer, tool_result
from lightjob.store import LightjobError


def fake_app(status_value):
    return SimpleNamespace(status=lambda job=None: status_value)


def sample_report(with_path=False, with_meta=True):
    mutants = [{"id": f"m{i}", "file": "lightjob/server.py", "line": 100 + i, "operator": "cmp",
                "before": "a > b", "after": "a >= b", "killed": True, "seconds": 0.4, "detail": "ok " * 30}
               for i in range(12)]
    report = {
        "passed": True,
        "checks": {
            "apply": {"passed": True, "detail": "applied cleanly " * 20},
            "scope": {"passed": True, "files": ["lightjob/server.py"], "detail": "in scope " * 20},
            "gate": {"passed": True, "commands": [
                {"command": "python -m compileall -q lightjob tests", "exit_code": 0, "seconds": 0.2, "log": "c.log",
                 "output": "ok " * 40},
                {"command": "python -m unittest discover -s tests -q", "exit_code": 0, "seconds": 1.8, "log": "t.log",
                 "output": "Ran 100 tests " * 40},
            ]},
            "mutants": {"passed": True, "made": 12, "killed": 12, "results": mutants, "detail": "all killed " * 20},
        },
        "open_items": [{"id": "item-1", "kind": "deviation", "file": "notes.md", "line": None,
                        "text": "R1: minor note", "extra": "x" * 200}],
    }
    if with_meta:
        report["delivery"] = 1
        report["judged"] = "2026-01-01T00:00:00Z"
    if with_path:
        report["path"] = "/tmp/reports/1.json"
    return report


class StatusListTests(unittest.TestCase):
    def test_empty_and_boundary_lists_are_unchanged(self):
        empty = {"jobs": []}
        self.assertEqual(status_answer(empty), {"jobs": []})
        self.assertNotIn("total", status_answer(empty))
        self.assertNotIn("more", status_answer(empty))
        exact = {"jobs": [{"id": str(i)} for i in range(1, STATUS_LIMIT + 1)]}
        self.assertEqual(status_answer(exact), exact)
        self.assertNotIn("total", status_answer(exact))
        self.assertNotIn("more", status_answer(exact))

    def test_default_limit_returns_newest_twenty_with_total_and_more(self):
        jobs = [{"id": str(i), "state": "paid"} for i in range(1, 26)]
        ans = status_answer({"jobs": jobs})
        self.assertEqual(ans, {"jobs": jobs[-20:], "total": 25, "more": 5})
        res = tool_result(fake_app({"jobs": jobs}), {"name": "job_status", "arguments": {}})
        self.assertFalse(res["isError"])
        self.assertEqual(json.loads(res["content"][0]["text"]), ans)

    def test_tool_result_applies_custom_limit_and_boundary_values(self):
        jobs = [{"id": str(i)} for i in range(1, 11)]
        app = fake_app({"jobs": jobs})
        for limit, expected in [
            (3, {"jobs": jobs[-3:], "total": 10, "more": 7}),
            (1, {"jobs": jobs[-1:], "total": 10, "more": 9}),
            (STATUS_LIMIT_MAX, {"jobs": jobs}),
        ]:
            res = tool_result(app, {"name": "job_status", "arguments": {"limit": limit}})
            self.assertFalse(res["isError"])
            self.assertEqual(json.loads(res["content"][0]["text"]), expected)

    def test_schema_and_invalid_limit_arguments(self):
        props = TOOL_NAMES["job_status"]["inputSchema"]["properties"]
        self.assertEqual((props["limit"]["type"], props["limit"]["minimum"], props["limit"]["maximum"]),
                         ("integer", 1, STATUS_LIMIT_MAX))
        self.assertTrue(props["limit"]["description"])
        app = fake_app({"jobs": []})
        for args in ({"limit": 0}, {"limit": STATUS_LIMIT_MAX + 1}, {"limit": True}, {"limit": False},
                     {"limit": "5"}, {"limit": 2.5}, {"limit": None}, {"job": "1", "limit": 5}):
            with self.subTest(args=args):
                with self.assertRaises(LightjobError):
                    call_tool(app, "job_status", args)
                self.assertTrue(tool_result(app, {"name": "job_status", "arguments": args})["isError"])


class StatusSingleJobTests(unittest.TestCase):
    def test_minimal_and_non_status_dicts(self):
        self.assertEqual(status_answer({"id": "1", "state": "open"}), {"id": "1", "state": "open"})
        self.assertEqual(status_answer({"job": "1"}), {"job": "1"})
        self.assertEqual(status_answer({"id": "1", "state": "open", "jobs": [{"id": "2"}]}), {"id": "1", "state": "open"})
        self.assertEqual(status_answer({"id": "1", "state": "open", "job": "raw"}), {"id": "1", "state": "open"})
        self.assertEqual(status_answer({"id": "1", "job": {"repo": "/r", "spec": "raw"}}), {"id": "1", "repo": "/r"})

    def test_single_job_projection_and_size_reduction(self):
        raw = {
            "id": "518", "title": "compact", "state": "merged", "rounds": 1, "bounty": 5,
            "judging": {"delivery": 1, "seconds": 1.2}, "last_fail_reason": None, "closed_reason": None,
            "questions": [{"id": "q1", "text": "ok?"}], "versions": [{"version": 1, "rel": "docs/spec.md"}],
            "notes": [{"text": "note"}], "ignored_top": "drop",
            "reports": [sample_report(with_path=False, with_meta=True), sample_report(with_path=True, with_meta=False)],
            "merges": [{"attempt": 1, "delivery": 1, "merged": True, "head": "abc123",
                        "failed": None, "attempted": "2026-01-01T00:01:00Z", "commands": [{"log": "huge" * 200}]}],
            "job": {
                "id": "518", "repo": "/repo", "commit": "deadbeef",
                "spec": {"rel": "docs/spec.md", "sha256": "aaa", "text": "body " * 200},
                "deliveries": [{"n": 1, "sha256": "bbb", "delivered": "2026-01-01T00:00:00Z", "version": 1,
                                "files": ["a"]}],
                "verdicts": [{"delivery": 1, "pass": True, "answers": []}], "payment": {"amount": 5},
                "extra_job": "drop",
            },
        }
        res = tool_result(fake_app(raw), {"name": "job_status", "arguments": {"job": "518"}})
        self.assertFalse(res["isError"])
        ans = json.loads(res["content"][0]["text"])
        self.assertLessEqual(len(dumps(ans)) * 2, len(dumps(raw)))
        self.assertNotIn("job", ans)
        self.assertNotIn("ignored_top", ans)
        self.assertEqual((ans["id"], ans["title"], ans["state"], ans["rounds"], ans["bounty"]),
                         ("518", "compact", "merged", 1, 5))
        self.assertEqual((ans["judging"], ans["last_fail_reason"], ans["closed_reason"]),
                         ({"delivery": 1, "seconds": 1.2}, None, None))
        self.assertEqual((ans["questions"], ans["versions"], ans["notes"]),
                         ([{"id": "q1", "text": "ok?"}], [{"version": 1, "rel": "docs/spec.md"}], [{"text": "note"}]))
        self.assertEqual((ans["repo"], ans["commit"], ans["spec"], ans["payment"]),
                         ("/repo", "deadbeef", {"rel": "docs/spec.md", "sha256": "aaa"}, {"amount": 5}))
        self.assertEqual(ans["deliveries"], [{"n": 1, "sha256": "bbb", "delivered": "2026-01-01T00:00:00Z", "version": 1}])
        self.assertEqual(ans["verdicts"], [{"delivery": 1, "pass": True}])
        self.assertEqual(ans["merges"], [{"attempt": 1, "delivery": 1, "merged": True, "head": "abc123",
                                          "failed": None, "attempted": "2026-01-01T00:01:00Z"}])
        r0, r1 = ans["reports"]
        self.assertEqual((r0["delivery"], r0["judged"]), (1, "2026-01-01T00:00:00Z"))
        self.assertNotIn("report", r0)
        self.assertEqual(r0["checks"], {"apply": {"passed": True}, "scope": {"passed": True},
                                        "gate": {"passed": True}, "mutants": {"passed": True}})
        self.assertEqual(r0["open_items"], [["item-1", "deviation", "notes.md", None, "R1: minor note"]])
        self.assertNotIn("delivery", r1)
        self.assertNotIn("judged", r1)
        self.assertEqual(r1["report"], "/tmp/reports/1.json")


if __name__ == "__main__":
    unittest.main()
