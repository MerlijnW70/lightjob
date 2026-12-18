import json
import sys
import tempfile
from pathlib import Path

from lightjob.context import context_items, resolve
from lightjob.jobs import FINAL_MESSAGE
from lightjob.server import brief_answer, tool_result
from lightjob.store import LightjobError
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lightjob import FENCE, GATE_ANSWER, JobCase, git, load_tests, make_spec

PYTHON_LINES = [
    "import os",
    "",
    "",
    "def answer():",
    "    value = 41",
    "",
    "    if value:",
    "        return value + 1",
    "    return 0",
    "",
    "",
    "class Box:",
    "    def __init__(self):",
    "        self.x = (",
    "            1,",
    "        )",
    "",
    "    def get(self):",
    "        return self.x",
    "",
    "",
    "def wide(",
    "    a,",
    "    b,",
    "):",
    "    return a + b",
    "",
    "",
    "async def later(): return 1",
    "X = 1",
    "def tail(",
    "    a,",
]
RUST_LINES = [
    "use std::fmt;",
    "",
    "pub struct Unit;",
    "",
    "pub struct Point {",
    "    x: i32,",
    "}",
    "",
    "impl<T> Wrap<T> {",
    "    fn get(&self) {}",
    "}",
    "",
    "pub fn new(x: [i32; 1]) -> Point {",
    "    if x[0] > 0 {",
    "        Point { x: x[0] }",
    "    } else {",
    "        Point { x: 0 }",
    "    }",
    "}",
    "",
    "pub fn long(",
    "    a: i32,",
    ") {",
    "    let b = a;",
    "}",
    "",
    "fn last() {}",
    "",
    "fn open() {",
    "    let a = 1;",
]
RUST_ITEM_LINES = [
    "// pub enum Ignored {}",
    "// pub const HIDDEN: i32 = 1;",
    "    // pub trait IndentedIgnored {}",
    "",
    "pub fn inspect(p: *const Point, s: &'static State) -> i32 { 0 }",
    "",
    "pub const FIXED_DT: f32 = 1.0 / 60.0;",
    "pub type NodeId = u16;",
    "pub static COUNT: usize = 0;",
    "pub static mut TOTAL: usize = 1;",
    "",
    "pub const LUT: [u8; 2] = [",
    "    1,",
    "    2,",
    "];",
    "",
    "pub const ORIGIN: Point = Point {",
    "    x: 0,",
    "    y: 0,",
    "};",
    "",
    "pub const POINTS: [Point; 2] = [",
    "    Point { x: 0 },",
    "    Point { x: 1 },",
    "];",
    "",
    "pub enum State {",
    "    Idle = 0,",
    "    Walk = 1,",
    "}",
    "",
    "pub enum InlineState { Idle = 0, Walk = 1 }",
    "",
    "pub trait Mover {",
    "    fn step(&mut self, dt: f32);",
    "}",
    "",
    "pub const fn answer() -> i32 { 42 }",
]
JS_LINES = [
    "// export const HIDDEN = 0;",
    "export const LIMIT = 10;",
    "",
    "export const CONFIG = {",
    "    limit: 10,",
    "};",
    "",
    "export const STEPS = [",
    "    1,",
    "    2,",
    "];",
]
BIG = "\n".join("y" * 99 for _ in range(130))
EXACT = "z" * 12000
GATE_RULE = "Run the gate with job_gate; do not read full logs."


def lines(source, start, end):
    return "\n".join(source[start - 1:end])


def context_spec(refs):
    return make_spec([GATE_ANSWER], [FENCE + "lightjob-context", *refs, FENCE, ""])


class ContextCase(JobCase):
    extra_files = (("src/ctx.py", "\n".join(PYTHON_LINES) + "\n"), ("src/lib.rs", "\n".join(RUST_LINES) + "\n"),
                   ("big.txt", BIG + "\n"), ("exact.txt", EXACT + "\n"))

    def setUp(self):
        super().setUp()
        self.ctx_commit = self.head

    def items(self, refs):
        return context_items(str(self.repo), self.ctx_commit, refs)

    def post_spec(self, text):
        (self.repo / "docs" / "ctx.md").write_text(text, encoding="utf-8")
        git(["add", "-A"], self.repo)
        git(["commit", "--quiet", "-m", "context spec"], self.repo)
        return self.app.post("docs/ctx.md", str(self.repo), git(["rev-parse", "HEAD"], self.repo), 1, "ctx")["id"]


class PythonNameTests(ContextCase):
    def test_function_ends_at_its_last_indented_line(self):
        self.assertEqual(self.items(["src/ctx.py#answer"]),
                         [{"ref": "src/ctx.py#answer", "text": lines(PYTHON_LINES, 4, 9)}])

    def test_class_takes_its_methods(self):
        self.assertEqual(self.items(["src/ctx.py#Box"])[0]["text"], lines(PYTHON_LINES, 12, 19))

    def test_method_inside_a_class(self):
        self.assertEqual(self.items(["src/ctx.py#get"])[0]["text"], lines(PYTHON_LINES, 18, 19))

    def test_signature_over_several_lines(self):
        self.assertEqual(self.items(["src/ctx.py#wide"])[0]["text"], lines(PYTHON_LINES, 22, 26))

    def test_one_line_definition(self):
        self.assertEqual(self.items(["src/ctx.py#later"])[0]["text"], "async def later(): return 1")

    def test_unclosed_signature_runs_to_the_end(self):
        self.assertEqual(self.items(["src/ctx.py#tail"])[0]["text"], lines(PYTHON_LINES, 31, 32))


class RustNameTests(ContextCase):
    def test_struct_without_body(self):
        self.assertEqual(self.items(["src/lib.rs#Unit"])[0]["text"], "pub struct Unit;")

    def test_struct_with_body(self):
        self.assertEqual(self.items(["src/lib.rs#Point"])[0]["text"], lines(RUST_LINES, 5, 7))

    def test_generic_impl(self):
        self.assertEqual(self.items(["src/lib.rs#Wrap"])[0]["text"], lines(RUST_LINES, 9, 11))

    def test_fn_with_nested_braces_and_a_semicolon_in_brackets(self):
        self.assertEqual(self.items(["src/lib.rs#new"])[0]["text"], lines(RUST_LINES, 13, 19))

    def test_fn_with_signature_over_several_lines(self):
        self.assertEqual(self.items(["src/lib.rs#long"])[0]["text"], lines(RUST_LINES, 21, 25))

    def test_fn_on_one_line(self):
        self.assertEqual(self.items(["src/lib.rs#last"])[0]["text"], "fn last() {}")
        self.assertEqual(self.items(["src/lib.rs#get"])[0]["text"], "    fn get(&self) {}")

    def test_unclosed_fn_runs_to_the_end(self):
        self.assertEqual(self.items(["src/lib.rs#open"])[0]["text"], lines(RUST_LINES, 29, 30))


class BraceItemTests(ContextCase):
    extra_files = ContextCase.extra_files + (
        ("src/items.rs", "\n".join(RUST_ITEM_LINES) + "\n"),
        ("src/config.js", "\n".join(JS_LINES) + "\n"),
    )

    def resolved(self, ref):
        return resolve(str(self.repo), self.ctx_commit, ref)

    def test_single_line_const_type_and_static(self):
        self.assertEqual(self.resolved("src/items.rs#FIXED_DT"), "pub const FIXED_DT: f32 = 1.0 / 60.0;")
        self.assertEqual(self.items(["src/items.rs#FIXED_DT"])[0]["text"], "pub const FIXED_DT: f32 = 1.0 / 60.0;")
        self.assertEqual(self.resolved("src/items.rs#NodeId"), "pub type NodeId = u16;")
        self.assertEqual(self.items(["src/items.rs#NodeId"])[0]["text"], "pub type NodeId = u16;")
        self.assertEqual(self.resolved("src/items.rs#COUNT"), "pub static COUNT: usize = 0;")
        self.assertEqual(self.items(["src/items.rs#COUNT"])[0]["text"], "pub static COUNT: usize = 0;")
        self.assertEqual(self.resolved("src/items.rs#TOTAL"), "pub static mut TOTAL: usize = 1;")
        with self.assertRaises(LightjobError):
            self.resolved("src/items.rs#mut")

    def test_multiline_array_and_struct_const(self):
        self.assertEqual(self.items(["src/items.rs#LUT"])[0]["text"], lines(RUST_ITEM_LINES, 12, 15))
        self.assertEqual(self.resolved("src/items.rs#LUT"), lines(RUST_ITEM_LINES, 12, 15))
        self.assertEqual(self.items(["src/items.rs#ORIGIN"])[0]["text"], lines(RUST_ITEM_LINES, 17, 20))
        self.assertEqual(self.items(["src/items.rs#POINTS"])[0]["text"], lines(RUST_ITEM_LINES, 22, 25))

    def test_enum_and_trait_blocks(self):
        self.assertEqual(self.items(["src/items.rs#State"])[0]["text"], lines(RUST_ITEM_LINES, 27, 30))
        self.assertEqual(self.resolved("src/items.rs#State"), lines(RUST_ITEM_LINES, 27, 30))
        self.assertEqual(self.items(["src/items.rs#InlineState"])[0]["text"],
                         "pub enum InlineState { Idle = 0, Walk = 1 }")
        self.assertEqual(self.items(["src/items.rs#Mover"])[0]["text"], lines(RUST_ITEM_LINES, 34, 36))

    def test_const_fn_resolves_name_and_not_fn_keyword(self):
        self.assertEqual(self.items(["src/items.rs#answer"])[0]["text"], "pub const fn answer() -> i32 { 42 }")
        with self.assertRaises(LightjobError):
            self.items(["src/items.rs#fn"])

    def test_javascript_export_const_items(self):
        self.assertEqual(self.items(["src/config.js#LIMIT"])[0]["text"], "export const LIMIT = 10;")
        self.assertEqual(self.items(["src/config.js#CONFIG"])[0]["text"], lines(JS_LINES, 4, 6))
        self.assertEqual(self.items(["src/config.js#STEPS"])[0]["text"], lines(JS_LINES, 8, 11))
        with self.assertRaises(LightjobError):
            self.items(["src/config.js#HIDDEN"])

    def test_commented_declarations_are_ignored(self):
        for ref in ("src/items.rs#Ignored", "src/items.rs#HIDDEN", "src/items.rs#IndentedIgnored"):
            with self.assertRaises(LightjobError):
                self.items([ref])


class RangeTests(ContextCase):
    def test_ranges_are_inclusive_and_one_based(self):
        self.assertEqual(self.items(["src/ctx.py:1-1", "src/lib.rs:29-30", "src/ctx.py:4-5"]), [
            {"ref": "src/ctx.py:1-1", "text": "import os"},
            {"ref": "src/lib.rs:29-30", "text": lines(RUST_LINES, 29, 30)},
            {"ref": "src/ctx.py:4-5", "text": lines(PYTHON_LINES, 4, 5)},
        ])


class CapTests(ContextCase):
    def test_text_past_the_cap_is_cut(self):
        items = self.items(["big.txt:1-100", "big.txt:1-30", "src/ctx.py:1-1"])
        first = "\n".join("y" * 99 for _ in range(100))
        self.assertEqual(items[0], {"ref": "big.txt:1-100", "text": first})
        self.assertEqual(items[1], {"ref": "big.txt:1-30", "text": BIG[:12000 - len(first)], "cut": True})
        self.assertEqual(items[2], {"ref": "src/ctx.py:1-1", "text": "", "cut": True})
        self.assertEqual(sum(len(i["text"]) for i in items), 12000)

    def test_text_that_ends_at_the_cap_is_not_cut(self):
        self.assertEqual(self.items(["exact.txt:1-1", "src/ctx.py:1-1"]), [
            {"ref": "exact.txt:1-1", "text": EXACT},
            {"ref": "src/ctx.py:1-1", "text": "", "cut": True},
        ])


class BriefContextTests(ContextCase):
    def test_brief_gives_context_in_block_order(self):
        job = self.post_spec(context_spec(["src/lib.rs#last", "src/ctx.py:1-1"]))
        brief = self.app.brief(job)
        self.assertEqual(brief["context"], [{"ref": "src/lib.rs#last", "text": "fn last() {}"},
                                            {"ref": "src/ctx.py:1-1", "text": "import os"}])
        self.assertEqual(list(brief).index("context"), list(brief).index("env") + 1)
        answer = json.loads(tool_result(self.app, {"name": "job_brief", "arguments": {"job": job}})
                            ["content"][0]["text"])
        self.assertEqual(answer["context"], brief["context"])

    def test_spec_without_context_leaves_it_out(self):
        brief = self.app.brief(self.job)
        self.assertNotIn("context", brief)
        self.assertNotIn("context", brief_answer(brief))

    def test_brief_ends_deliver_with_the_final_message_and_has_the_gate_rule(self):
        brief = self.app.brief(self.job)
        self.assertEqual(FINAL_MESSAGE,
                         "Final message: the delivery sha256, the gate result, the deviations. Nothing else.")
        self.assertTrue(brief["deliver"]["text"].endswith(" " + FINAL_MESSAGE))
        self.assertEqual(list(brief["deliver"])[-1], "text")
        self.assertEqual(brief["rules"][-1], GATE_RULE)


class RefusalTests(ContextCase):
    def refused(self, ref, message):
        with self.assertRaises(LightjobError) as caught:
            self.post_spec(context_spec(["src/ctx.py:1-1", ref]))
        self.assertIn(repr(ref), str(caught.exception))
        self.assertIn(message, str(caught.exception))

    def test_missing_file(self):
        self.refused("src/gone.py:1-2", "src/gone.py, which is not in commit")

    def test_range_outside_the_file(self):
        self.refused("src/ctx.py:0-2", "outside src/ctx.py, which has 32 lines")
        self.refused("src/ctx.py:30-33", "outside src/ctx.py, which has 32 lines")
        self.refused("src/ctx.py:5-4", "outside src/ctx.py")

    def test_name_not_found(self):
        self.refused("src/ctx.py#nothing", "names nothing, which is not defined in src/ctx.py")
        self.refused("src/lib.rs#value", "names value, which is not defined in src/lib.rs")

    def test_malformed_line(self):
        self.refused("src/ctx.py", "is malformed")

    def test_good_context_posts(self):
        job = self.post_spec(context_spec(["src/ctx.py:32-32", "src/ctx.py#answer"]))
        self.assertEqual(self.app.brief(job)["context"][0]["text"], "    a,")


class GateTests(JobCase):
    gate_lines = ["python -c \"import os, sys; sys.exit(0 if os.environ.get('LJ_FLAG') == 'on' else 4)\"",
                  "python -c \"import sys; [print('row', i) for i in range(40)]; sys.exit(3)\""]

    def spec_text(self):
        return make_spec(self.gate_lines, [FENCE + "lightjob-env", "LJ_FLAG=on", FENCE, ""])

    def clone(self):
        worker = self.base / "mine"
        git(["clone", "--quiet", str(self.repo), str(worker)], self.base)
        return worker

    def gate(self, directory):
        result = tool_result(self.app, {"name": "job_gate", "arguments": {"job": self.job, "dir": str(directory)}})
        return result["isError"], result["content"][0]["text"]

    def test_failing_command_gives_its_last_thirty_lines(self):
        error, text = self.gate(self.clone())
        self.assertFalse(error)
        answer = json.loads(text)
        self.assertEqual(answer["gate"], "full")
        rows = answer["commands"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0], [0, rows[0][1]])
        self.assertIsInstance(rows[0][1], float)
        self.assertEqual(rows[1], [3, rows[1][1], "\n".join(f"row {i}" for i in range(10, 40))])

    def test_not_a_clone_is_an_error_naming_the_dir(self):
        with tempfile.TemporaryDirectory() as other:
            error, text = self.gate(other)
            self.assertTrue(error)
            self.assertIn(str(Path(other).resolve()), text)
            git(["init", "--quiet"], other)
            error, text = self.gate(other)
            self.assertTrue(error)
            self.assertIn("is not a git clone of the job's repository", text)


class PassingGateTests(JobCase):
    def test_passing_gate_gives_exit_codes_and_seconds_only(self):
        worker = self.base / "mine"
        git(["clone", "--quiet", str(self.repo), str(worker)], self.base)
        (worker / "src" / "app.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
        rows = self.app.gate(self.job, str(worker))["commands"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], 0)
        self.assertEqual(len(rows[0]), 2)
