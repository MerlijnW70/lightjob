import inspect
import json
import re
import unittest
from pathlib import Path

from lightjob import judge, server

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
MAX_LINES = 150
SECTIONS = ["lightjob", "The loop", "Installing and connecting", "Tools", "Spec format", "Gate options",
            "Running the tests"]


def table_names(text, header):
    lines = text.split("\n")
    start = next(i for i, line in enumerate(lines) if line.startswith(f"| {header} |"))
    names = []
    for line in lines[start + 2:]:
        if not line.startswith("|"):
            break
        names.append(line.split("|")[1].strip().strip("`"))
    return names


def code_tools():
    return [tool["name"] for tool in server.TOOLS]


def code_blocks():
    found = set()
    for path in (ROOT / "lightjob").glob("*.py"):
        found.update(re.findall(r'fenced_block\(\s*\w+,\s*"(lightjob-[a-z]+)"', path.read_text(encoding="utf-8")))
    return sorted(found)


def code_options():
    group = re.search(r'\(([a-z-]+(?:\|[a-z-]+)+)\)', inspect.getsource(judge.parse_spec))
    return group.group(1).split("|")


def difference(what, documented, actual):
    missing = sorted(set(actual) - set(documented))
    extra = sorted(set(documented) - set(actual))
    duplicated = sorted({name for name in documented if documented.count(name) > 1})
    if not (missing or extra or duplicated):
        return ""
    return f"{what}: missing from the README {missing}, extra in the README {extra}, listed twice {duplicated}"


def with_row(text, header, name):
    lines = text.split("\n")
    at = next(i for i, line in enumerate(lines) if line.startswith(f"| {header} |"))
    lines.insert(at + 2, f"| `{name}` | invented |")
    return "\n".join(lines)


def without_row(text, header, name):
    lines = text.split("\n")
    at = next(i for i, line in enumerate(lines) if line.startswith(f"| {header} |"))
    row = next(i for i in range(at + 2, len(lines)) if lines[i].startswith(f"| `{name}` |"))
    del lines[row]
    return "\n".join(lines)


TABLES = [
    ("Tool", "tools", code_tools),
    ("Block", "blocks", code_blocks),
    ("Option", "gate options", code_options),
]


class ReadmeTest(unittest.TestCase):
    def setUp(self):
        self.text = README.read_text(encoding="utf-8")

    def test_tables_match_the_code(self):
        for header, what, actual in TABLES:
            with self.subTest(table=what):
                self.assertEqual(difference(what, table_names(self.text, header), actual()), "")

    def test_the_code_lists_what_the_tables_cover(self):
        self.assertGreaterEqual(len(code_tools()), 13)
        self.assertIn("lightjob-gate", code_blocks())
        self.assertIn("lightjob-merge", code_blocks())
        self.assertIn("mutants-budget", code_options())
        self.assertIn("sibling", code_options())

    def test_a_missing_row_is_named(self):
        for header, what, actual in TABLES:
            for name in actual():
                with self.subTest(table=what, name=name):
                    changed = without_row(self.text, header, name)
                    message = difference(what, table_names(changed, header), actual())
                    self.assertIn(f"missing from the README ['{name}']", message)
                    self.assertIn("extra in the README []", message)

    def test_an_extra_row_is_named(self):
        for header, what, actual in TABLES:
            with self.subTest(table=what):
                changed = with_row(self.text, header, "invented-name")
                message = difference(what, table_names(changed, header), actual())
                self.assertIn("extra in the README ['invented-name']", message)
                self.assertIn("missing from the README []", message)

    def test_a_repeated_row_is_named(self):
        for header, what, actual in TABLES:
            with self.subTest(table=what):
                name = actual()[0]
                changed = with_row(self.text, header, name)
                self.assertIn(f"listed twice ['{name}']", difference(what, table_names(changed, header), actual()))

    def test_agreement_gives_no_message(self):
        self.assertEqual(difference("x", ["a", "b"], ["b", "a"]), "")

    def test_config_examples_start_lightjob(self):
        blocks = re.findall(r"^```json\n(.*?)^```", self.text, re.M | re.S)
        self.assertEqual(len(blocks), 3)
        for block in blocks:
            entry = json.loads(block)["mcpServers"]["lightjob"]
            args = entry["args"]
            as_module = entry["command"] in ("python", "python3") and args[:2] == ["-m", "lightjob"]
            as_script = entry["command"] == "lightjob"
            self.assertTrue(as_module or as_script, entry)

    def test_each_client_has_an_example(self):
        for client in ("Claude Code", "Gemini CLI", "Antigravity"):
            self.assertRegex(self.text, rf"(?m)^{client}:\n\n```json\n")

    def test_length_and_sections(self):
        self.assertLessEqual(len(self.text.split("\n")), MAX_LINES)
        headings = re.findall(r"^#{1,2} (.*)$", self.text, re.M)
        self.assertEqual(headings, SECTIONS)

    def test_state_directory_rule_matches_the_code(self):
        self.assertIn("`--dir`", self.text)
        self.assertIn("`LIGHTJOB_DIR`", self.text)
        self.assertIn("`~/.lightjob`", self.text)
        source = inspect.getsource(server.state_dir)
        self.assertLess(source.index("explicit"), source.index("LIGHTJOB_DIR"))
        self.assertLess(source.index("LIGHTJOB_DIR"), source.index(".lightjob"))


if __name__ == "__main__":
    unittest.main()
