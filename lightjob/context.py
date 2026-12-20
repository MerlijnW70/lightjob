import re

from . import judge
from .store import LightjobError

CONTEXT_CAP = 12000
RANGE = re.compile(r"(?P<path>[^#]+):(?P<start>[0-9]+)-(?P<end>[0-9]+)")
NAMED = re.compile(r"(?P<path>[^#]+)#(?P<name>[A-Za-z_][A-Za-z0-9_]*)")
PYTHON_DEF = r"\s*(?:async\s+def|def|class)\s+{}\b"
BRACE_DEF = r"(?!\s*//).*(?:^|\s)(?:fn|struct|impl|class|function|enum|trait|type|const(?!\s+(?:fn|unsafe|extern)\b)|static(?:\s+mut)?(?!\s+mut\b))(?:\s*<[^>]*>)?\s+{}\b"


def parse_context(text):
    return judge.fenced_block(text, "lightjob-context")


def indent_of(line):
    return len(line) - len(line.lstrip())


def python_end(lines, index):
    indent = indent_of(lines[index])
    depth = 0
    number = index
    while number < len(lines):
        code = lines[number]
        depth += code.count("(") + code.count("[") - code.count(")") - code.count("]")
        number += 1
        if depth <= 0:
            break
    end = number
    for later in range(number, len(lines)):
        text = lines[later]
        if text.strip():
            if indent_of(text) <= indent:
                break
            end = later + 1
    return end


def brace_end(lines, index):
    depth = 0
    nest = 0
    opened = False
    for number in range(index, len(lines)):
        for char in lines[number]:
            if char in "([":
                nest += 1
            elif char in ")]":
                nest -= 1
            elif char == "{":
                depth += 1
                opened = opened or nest == 0
            elif char == "}":
                depth -= 1
            elif char == ";" and nest == 0 and not opened:
                return number + 1
        if opened and depth <= 0:
            return number + 1
    return len(lines)


def definition(lines, path, name, ref):
    python = path.endswith(".py")
    pattern = re.compile((PYTHON_DEF if python else BRACE_DEF).format(re.escape(name)))
    for index, line in enumerate(lines):
        if pattern.match(line):
            return index + 1, python_end(lines, index) if python else brace_end(lines, index)
    raise LightjobError(f"the context line {ref!r} names {name}, which is not defined in {path}")


def resolve(repo, commit, ref):
    ranged = RANGE.fullmatch(ref)
    named = NAMED.fullmatch(ref)
    if ranged is None and named is None:
        raise LightjobError(f"the context line {ref!r} is malformed; write path:start-end or path#name")
    path = (ranged or named).group("path")
    shown = judge.git(["show", f"{commit}:{path}"], cwd=repo, check=False)
    if shown.returncode != 0:
        raise LightjobError(f"the context line {ref!r} names {path}, which is not in commit {commit}")
    lines = shown.stdout.removeprefix("\ufeff").splitlines()
    if named is not None:
        start, end = definition(lines, path, named.group("name"), ref)
    else:
        start, end = int(ranged.group("start")), int(ranged.group("end"))
        if not 1 <= start <= end <= len(lines):
            raise LightjobError(f"the context line {ref!r} is outside {path}, which has {len(lines)} lines")
    return "\n".join(lines[start - 1:end])


def context_items(repo, commit, refs):
    items = []
    used = 0
    for ref in refs:
        text = resolve(repo, commit, ref)
        room = CONTEXT_CAP - used
        item = {"ref": ref, "text": text[:room]}
        if len(text) > room:
            item["cut"] = True
        used += len(item["text"])
        items.append(item)
    return items
