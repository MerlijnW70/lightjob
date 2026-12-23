import hashlib
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import cargomutants, inspecting, mutants, numbers
from .store import LightjobError, sha256_file

DEFAULT_TIMEOUT = 1800
DEFAULT_MUTANTS = 3
DEFAULT_BUDGET = 60
MIN_REPEAT = 2
MAX_REPEAT = 50
MAX_LOAD = 256
BUSY_LOOP = ("import os, sys, threading\n"
             "threading.Thread(target=lambda: (sys.stdin.read(), os._exit(0)), daemon=True).start()\n"
             "while True: pass\n")
MIN_ROUNDS = 1
MAX_ROUNDS = 20
MIN_DIFF = 1
MAX_DIFF = 100000

SHORTCUT_MARKERS = (
    "TODO",
    "FIXME",
    "XXX",
    "todo!(",
    "unimplemented!(",
    "#[ignore",
    "@pytest.mark.skip",
    "allow(",
    "noqa",
)
PYTHON_SUFFIXES = (".py", ".pyi")
C_STYLE_SUFFIXES = (".rs", ".js", ".ts", ".c", ".h", ".cpp", ".go", ".java", ".tsx", ".jsx", ".mjs", ".cjs", ".cc",
                    ".hpp", ".cs", ".kt", ".swift")
PYTHON_COMMENT_PREFIXES = ("#",)
C_STYLE_COMMENT_PREFIXES = ("//", "///", "//!", "/*")
DOCSTRING_OPEN = re.compile(r"[rRuU]?(\"\"\"|''')")
HEADER_START = re.compile(r"(async\s+def|def|class)\s")
DIFF_CONTEXT = "--unified=1000000"
BINARY_PROBE = 8000
SKIP_NAMES = r"(?:skip|[sS]kipTest|skip[iI]f|skipUnless|xfail|importorskip)"
SKIP_CONSTRUCT = re.compile(r"@(?:\w+\.)*" + SKIP_NAMES + r"\b"
                            r"|(?<![\w.])(?<!def )(?:\w+\.)*" + SKIP_NAMES + r"\s*\("
                            r"|(?<![\w.])(?:\w+\.)*mark\.(?:skip|skipif|xfail)\b"
                            r"|\bt\.Skip(?:Now|f)?\(")
STRING_LITERAL = re.compile(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`")
JUDGE_IDENTITY = ["-c", "user.name=lightjob judge", "-c", "user.email=judge@lightjob.invalid"]
ACCESS_ERRORS = ("permission denied", "unable to write new index file", "unable to write index file")
GIT_ATTEMPTS = 3
PROBE_SECONDS = 10
GIT_PAUSE = 0.2


def denied(text):
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    return any(marker in text.lower() for marker in ACCESS_ERRORS)


def retried(run, again, attempts=GIT_ATTEMPTS, pause=time.sleep):
    for attempt in range(1, attempts + 1):
        proc = run()
        if proc.returncode == 0 or not denied(proc.stderr) or attempt == attempts:
            return proc
        again()
        pause(GIT_PAUSE * attempt)


def created_paths(patch):
    lines = Path(patch).read_text(encoding="utf-8", errors="replace").splitlines()
    return [after[6:] for before, after in zip(lines, lines[1:]) if before == "--- /dev/null" and after.startswith("+++ b/")]


def split_command(command):
    tokens = shlex.split(command, posix=False)
    out = []
    for token in tokens:
        if len(token) >= 2 and token[0] == token[-1] and token[0] in ("'", '"'):
            out.append(token[1:-1])
        else:
            out.append(token)
    return out


def no_window():
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def group_options():
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def undo_failed(args, cwd):
    if "am" in args:
        for undo in ([*JUDGE_IDENTITY, "am", "--abort"], ["reset", "--quiet", "--hard"]):
            subprocess.run(["git", *undo], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, **no_window())
        for arg in args:
            patch = Path(cwd) / arg
            if arg.endswith(".patch") and patch.is_file():
                for rel in created_paths(patch):
                    (Path(cwd) / rel).unlink(missing_ok=True)
    if args[:1] == ["clone"]:
        shutil.rmtree(Path(cwd) / args[-1], ignore_errors=True)


def git(args, cwd, check=True):
    proc = retried(lambda: subprocess.run(
        ["git", "-c", "core.quotePath=false", *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        **no_window(),
    ), lambda: undo_failed(args, cwd))
    if check and proc.returncode != 0:
        raise LightjobError(f"git {' '.join(args)} failed in {cwd}: {proc.stderr.strip()}")
    return proc


def git_bytes(args, cwd, check=True):
    proc = retried(lambda: subprocess.run(
        ["git", "-c", "core.quotePath=false", "--no-optional-locks", *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        **no_window(),
    ), lambda: None)
    if check and proc.returncode != 0:
        error = proc.stderr.decode("utf-8", errors="replace").strip()
        raise LightjobError(f"git {' '.join(args)} failed in {cwd}: {error}")
    return proc


def delivery_diff(cwd, base):
    options = [DIFF_CONTEXT, "--no-color", "--no-ext-diff", "--no-renames", "--src-prefix=a/", "--dst-prefix=b/"]
    diff = git_bytes(["diff", *options, base, "HEAD"], cwd).stdout
    rows = git_bytes(["diff", "--numstat", "--no-renames", "-z", base, "HEAD"], cwd).stdout.split(b"\0")
    for path in [os.fsdecode(row[4:]) for row in rows if row.startswith(b"-\t-\t")]:
        shown = path.endswith(PYTHON_SUFFIXES + C_STYLE_SUFFIXES)
        if not shown:
            blob = git_bytes(["cat-file", "blob", f"HEAD:{path}"], cwd, check=False)
            shown = blob.returncode == 0 and b"\0" not in blob.stdout[:BINARY_PROBE]
        if shown:
            diff += git_bytes(["--literal-pathspecs", "diff", *options, "--text", base, "HEAD", "--", path], cwd).stdout
    return diff.replace(b"\r\n", b"\n").decode("utf-8", errors="replace")


def git_probe(args, cwd):
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", *args],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=PROBE_SECONDS,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
            **no_window(),
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


FENCE_RUN = re.compile(r" {0,3}(`{3,}(?=[^`]*$)|~{3,})(.*)$")


def fence_after(line, fence):
    found = FENCE_RUN.match(line)
    if found is None:
        return fence
    run, rest = found.groups()
    if fence is None:
        return run
    return None if run.startswith(fence) and not rest.strip() else fence


def fenced_block(text, name):
    text = text.replace("\r\n", "\n")
    opening = re.compile(r"^```" + re.escape(name) + r"[ \t]*\n(?=(.*?)^```[ \t]*$)", re.M | re.S)
    for match in opening.finditer(text):
        fence = None
        for line in text[:match.start()].split("\n"):
            fence = fence_after(line, fence)
        if fence is None or not fence.startswith("````"):
            return [line.strip() for line in match.group(1).split("\n") if line.strip()]


@dataclass
class GateSpec:
    scope: list
    commands: list
    timeout: float = DEFAULT_TIMEOUT
    warm: bool = False
    keep: list = field(default_factory=list)
    siblings: list = field(default_factory=list)
    comments_allowed: bool = False
    fast: list = field(default_factory=list)
    mutants: int = DEFAULT_MUTANTS
    mutants_budget: float = DEFAULT_BUDGET
    mutants_args: list = field(default_factory=list)
    repeat: int = 0
    load: int = 0
    max_rounds: int | None = None
    max_diff: int | None = None


SIBLING = re.compile(r"(?P<name>[A-Za-z0-9._-]+)=(?P<path>.+)@(?P<commit>[^@\s]+)")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


GATE_OPTIONS = ("timeout", "warm", "keep", "sibling", "comments", "mutants", "mutants-budget", "mutants-args",
                "fast", "repeat", "load", "max-rounds", "max-diff")


def parse_spec(text):
    scope = fenced_block(text, "lightjob-scope")
    gate = fenced_block(text, "lightjob-gate")
    if not scope:
        raise LightjobError("the spec has no non-empty ```lightjob-scope block; add one with one glob per line")
    if gate is None:
        raise LightjobError("the spec has no ```lightjob-gate block; add one with one command per line")
    spec = GateSpec(scope=scope, commands=[])
    budget_line = None
    for line in gate:
        option = re.fullmatch("(" + "|".join(GATE_OPTIONS) + r"):\s*(.*)", line)
        if option is None:
            spec.commands.append(line)
            continue
        key, value = option.group(1), option.group(2).strip()
        if key == "timeout":
            try:
                spec.timeout = float(value)
            except ValueError:
                spec.timeout = 0
            if not 0 < spec.timeout < math.inf:
                raise LightjobError(f"the gate line {line!r} must give a positive number of seconds")
        elif key == "warm":
            if value.lower() not in ("true", "false"):
                raise LightjobError(f"the gate line {line!r} must read warm: true or warm: false")
            spec.warm = value.lower() == "true"
        elif key == "comments":
            if value.lower() != "allowed":
                raise LightjobError(f"the gate line {line!r} must read comments: allowed")
            spec.comments_allowed = True
        elif key == "mutants":
            if value == "off":
                spec.mutants = None
                continue
            if value == "cargo":
                spec.mutants = "cargo"
                continue
            if re.fullmatch(r"[0-9]+", value) is None or not mutants.MIN_MUTANTS <= int(value) <= mutants.MAX_MUTANTS:
                raise LightjobError(f"the gate line {line!r} must read mutants: <n> with n from "
                                    f"{mutants.MIN_MUTANTS} to {mutants.MAX_MUTANTS}, or mutants: off, or mutants: cargo")
            spec.mutants = int(value)
        elif key == "mutants-budget":
            budget_line = line
            budget = re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value)
            spec.mutants_budget = -1.0 if budget is None else float(value)
        elif key == "mutants-args":
            if not value:
                raise LightjobError(f"the gate line {line!r} must give the words to pass after mutants-args:")
            spec.mutants_args.extend(value.split())
        elif key == "repeat":
            if re.fullmatch(r"[0-9]+", value) is None or not MIN_REPEAT <= int(value) <= MAX_REPEAT:
                raise LightjobError(f"the gate line {line!r} must read repeat: <n> with n from {MIN_REPEAT} to "
                                    f"{MAX_REPEAT}")
            spec.repeat = int(value)
        elif key == "load":
            if value == "auto":
                spec.load = max(0, (os.cpu_count() or 1) - 1)
                continue
            if re.fullmatch(r"[0-9]+", value) is None or int(value) > MAX_LOAD:
                raise LightjobError(f"the gate line {line!r} must read load: <k> with k from 0 to {MAX_LOAD}, "
                                    "or load: auto")
            spec.load = int(value)
        elif key == "max-rounds":
            if re.fullmatch(r"[0-9]+", value) is None or not MIN_ROUNDS <= int(value) <= MAX_ROUNDS:
                raise LightjobError(f"the gate line {line!r} must read max-rounds: <n> with n from "
                                    f"{MIN_ROUNDS} to {MAX_ROUNDS}")
            spec.max_rounds = int(value)
        elif key == "max-diff":
            if re.fullmatch(r"[0-9]+", value) is None or not MIN_DIFF <= int(value) <= MAX_DIFF:
                raise LightjobError(f"the gate line {line!r} must read max-diff: <n> with n from "
                                    f"{MIN_DIFF} to {MAX_DIFF}")
            spec.max_diff = int(value)
        elif key == "fast":
            if not value:
                raise LightjobError(f"the gate line {line!r} must name a command after fast:")
            spec.fast.append(value)
        elif key == "keep":
            if not value:
                raise LightjobError(f"the gate line {line!r} must name a path glob to keep")
            spec.keep.append(value)
        else:
            found = SIBLING.fullmatch(value)
            if found is None or found.group("name") in (".", ".."):
                raise LightjobError(f"the gate line {line!r} must read sibling: <name>=<path>@<commit>")
            spec.siblings.append({"name": found.group("name"), "path": found.group("path").strip(),
                                  "commit": found.group("commit")})
    if not spec.commands:
        raise LightjobError("the ```lightjob-gate block holds no command; add at least one")
    rules = cargomutants if spec.mutants == "cargo" else mutants
    if budget_line is None and spec.mutants == "cargo":
        spec.mutants_budget = cargomutants.DEFAULT_BUDGET
    if budget_line is not None and not rules.MIN_BUDGET <= spec.mutants_budget <= rules.MAX_BUDGET:
        raise LightjobError(f"the gate line {budget_line!r} must read mutants-budget: <s> with s from "
                            f"{rules.MIN_BUDGET} to {rules.MAX_BUDGET} seconds")
    names = [s["name"] for s in spec.siblings]
    if len(set(names)) != len(names):
        raise LightjobError(f"the gate block names a sibling twice: {', '.join(names)}")
    return spec


def parse_merge(text):
    lines = fenced_block(text, "lightjob-merge")
    if lines == []:
        raise LightjobError("the ```lightjob-merge block holds no command; add one command per line, or remove the "
                            "block to merge with the gate's commands")
    return lines


def parse_env(text):
    lines = fenced_block(text, "lightjob-env")
    env = {}
    for line in lines or []:
        name, sep, value = line.partition("=")
        if not sep or ENV_NAME.fullmatch(name) is None:
            raise LightjobError(
                f"the ```lightjob-env line {line!r} is malformed; write NAME=value with a name of letters, "
                "digits and underscores that does not start with a digit"
            )
        env[name] = value
    return env


FENCE_LINE = re.compile(r"\s{0,3}```")
HEADING_LINE = re.compile(r"\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
ITEM_REF = re.compile(r"\b[RE][0-9]+\b")
EXAMPLE_SPLIT = " => "
EVIDENCE_SPLIT = ": "
EVIDENCE_DIR = "evidence/"
EVIDENCE_LIMIT = 20 * 1024 * 1024
DRIVE = re.compile(r"[A-Za-z]:")


def spec_items(text, heading, letter):
    item_line = re.compile(re.escape(letter) + r"([0-9]+):\s+(\S.*)")
    items = None
    current = None
    inside = False
    fenced = False
    for line in text.replace("\r\n", "\n").split("\n"):
        if FENCE_LINE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        found = HEADING_LINE.match(line)
        if found:
            inside = found.group(1) == "##" and found.group(2) == heading
            if inside and items is None:
                items = []
            current = None
            continue
        if not inside:
            continue
        start = item_line.match(line.strip())
        if start:
            current = {"id": letter + start.group(1), "text": start.group(2).strip()}
            items.append(current)
        elif current is not None and line.strip():
            current["text"] += "\n" + line.strip()
    return items


def parse_examples(text):
    examples = []
    for line in fenced_block(text, "lightjob-examples") or []:
        call, sep, expect = line.partition(EXAMPLE_SPLIT)
        if not sep:
            raise LightjobError(
                f"the ```lightjob-examples line {line!r} has no ' => '; write one example per line as "
                "<call> => <expect>"
            )
        examples.append({"call": call.strip(), "expect": expect.strip()})
    return examples


def evidence_path_fault(path):
    if path.startswith(("/", "\\")) or DRIVE.match(path):
        return "is absolute"
    if ".." in re.split(r"[/\\]", path):
        return "leaves evidence/"
    return None


def parse_evidence(text):
    lines = fenced_block(text, "lightjob-evidence")
    if lines is None:
        return None
    if not lines:
        raise LightjobError("the ```lightjob-evidence block holds no item; add one <path>: <what it must show> "
                            "per line, or remove the block")
    items = []
    for line in lines:
        path, sep, what = line.partition(EVIDENCE_SPLIT)
        path, what = path.strip(), what.strip()
        if path.startswith(("evidence/", "evidence\\")):
            path = path[len(EVIDENCE_DIR):]
        if not sep or not path or not what:
            raise LightjobError(f"the ```lightjob-evidence line {line!r} is malformed; write <path>: <what it "
                                "must show>")
        fault = evidence_path_fault(path)
        if fault:
            raise LightjobError(f"the ```lightjob-evidence line {line!r} {fault}: its path must stay inside the "
                                "delivery's evidence/ directory")
        path = path.replace("\\", "/")
        if path in [item["file"] for item in items]:
            raise LightjobError(f"the ```lightjob-evidence line {line!r} lists {path} twice")
        items.append({"file": path, "text": what})
    return items


def evidence_check(tar_path, items, files_root):
    with tarfile.open(tar_path) as tar:
        members = {m.name: m for m in tar.getmembers() if m.isfile()}
        files = []
        found = []
        for item in items:
            member = members.get(EVIDENCE_DIR + item["file"])
            if member is None:
                files.append({"file": item["file"], "fault": "missing"})
                continue
            digest = hashlib.file_digest(tar.extractfile(member), "sha256").hexdigest()
            row = {"file": item["file"], "size": member.size, "sha256": digest}
            if member.size == 0:
                row["fault"] = "empty"
            elif member.size > EVIDENCE_LIMIT:
                row["fault"] = f"over {EVIDENCE_LIMIT} bytes"
            files.append(row)
            found.append({"kind": "evidence", "file": item["file"], "text": item["text"], "sha256": digest,
                          "path": str(Path(files_root) / EVIDENCE_DIR / item["file"])})
    faults = [f"{row['file']} is {row['fault']}" for row in files if "fault" in row]
    detail = "; ".join(faults) if faults else f"{len(files)} evidence file(s) present"
    return {"passed": not faults, "detail": detail, "files": files}, found


def parse_brief(text):
    requirements = spec_items(text, "Requirements", "R")
    edge_cases = spec_items(text, "Edge cases", "E")
    return {"has_requirements": requirements is not None, "requirements": requirements or [],
            "edge_cases": edge_cases or [], "examples": parse_examples(text)}


def check_brief(text):
    brief = parse_brief(text)
    if not brief["has_requirements"]:
        raise LightjobError("the spec has no ## Requirements section; add one with one R<number>: <text> item per line")
    ids = [item["id"] for item in brief["requirements"] + brief["edge_cases"]]
    twice = sorted({i for i in ids if ids.count(i) > 1})
    if twice:
        raise LightjobError(f"the spec has two items with the same id: {', '.join(twice)}; give each item its own id")
    return brief


def deviation_refs(line):
    return list(dict.fromkeys(ITEM_REF.findall(line)))


def glob_regex(pattern):
    out = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def outside_scope(paths, globs):
    regexes = [glob_regex(g) for g in globs]
    return [p for p in paths if not any(r.match(p) for r in regexes)]


HUNK_HEADER = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


def new_lines(diff):
    path = None
    line_no = 0
    new_left = 0
    for line in diff.replace("\r\n", "\n").split("\n"):
        in_hunk = new_left > 0
        new_left -= line[:1] in ("+", " ", "")
        if line.startswith("+++ ") and not in_hunk:
            target = inspecting.unquote_path(line[4:].rstrip("\t"))
            path = target[2:] if target.startswith("b/") else None
        elif line.startswith("@@"):
            found = re.match(r"@@ -\S+ \+(\d+)", line)
            line_no = int(found.group(1)) if found else 0
            counts = HUNK_HEADER.match(line)
            new_left = int(counts.group(2) or 1) if counts else 0
            if path is not None:
                yield path, line_no, None, False
        elif line.startswith("+") and path is not None:
            for piece in line[1:].split("\r"):
                yield path, line_no, piece, True
            line_no += 1
        elif line.startswith(" "):
            if path is not None:
                for piece in line[1:].split("\r"):
                    yield path, line_no, piece, False
            line_no += 1


def added_lines(diff):
    for path, line_no, text, added in new_lines(diff):
        if added:
            yield path, line_no, text


def diff_stats(diff):
    added = 0
    removed = 0
    old_left = 0
    new_left = 0
    for line in diff.replace("\r\n", "\n").split("\n"):
        if old_left > 0 or new_left > 0:
            if line.startswith("+"):
                added += len(line.split("\r"))
                new_left -= 1
            elif line.startswith("-"):
                removed += len(line.split("\r"))
                old_left -= 1
            elif line.startswith(" "):
                old_left -= 1
                new_left -= 1
        elif line.startswith("@@ "):
            match = HUNK_HEADER.match(line)
            if match:
                old_left = 1 if match.group(1) is None else int(match.group(1))
                new_left = 1 if match.group(2) is None else int(match.group(2))
    return {"added": added, "removed": removed, "total": added + removed}


def is_test_path(path):
    return any("test" in part.lower() for part in path.split("/"))


def shortcut_hits(diff):
    hits = []
    for path, line_no, text in added_lines(diff):
        markers = [m for m in SHORTCUT_MARKERS if m in text]
        near_test = is_test_path(path) or "test" in text.lower()
        if near_test:
            code = STRING_LITERAL.sub("\"\"", text)
            markers += [w for w in dict.fromkeys(m.group(0) for m in SKIP_CONSTRUCT.finditer(code))]
        if markers:
            hits.append({"file": path, "line": line_no, "text": text.strip(), "markers": markers})
    return hits


def comment_prefixes(path):
    if path.endswith(PYTHON_SUFFIXES):
        return PYTHON_COMMENT_PREFIXES
    if path.endswith(C_STYLE_SUFFIXES):
        return C_STYLE_COMMENT_PREFIXES
    return ()


class DocstringTracker:
    def __init__(self, line_no):
        self.module_start = line_no == 1
        self.header_depth = None
        self.after_header = False

    def opens_docstring(self, text):
        stripped = text.strip()
        if not stripped or stripped.startswith("#"):
            return False
        expected = self.module_start or self.after_header
        self.module_start = False
        self.after_header = False
        if self.header_depth is None and HEADER_START.match(stripped):
            self.header_depth = 0
        if self.header_depth is None:
            return expected and DOCSTRING_OPEN.match(stripped) is not None
        code = stripped.split("#", 1)[0].rstrip()
        self.header_depth += code.count("(") + code.count("[") - code.count(")") - code.count("]")
        if self.header_depth <= 0:
            self.after_header = code.endswith(":")
            self.header_depth = None
        return False


def block_comment_after(text, inside):
    i = 0
    while i < len(text):
        if inside:
            end = text.find("*/", i)
            if end < 0:
                return True
            inside = False
            i = end + 2
        elif text.startswith("//", i):
            return False
        elif text.startswith("/*", i):
            inside = True
            i += 2
        elif text[i] == "\"":
            i += 1
            while i < len(text) and text[i] != "\"":
                i += 2 if text[i] == "\\" else 1
            i += 1
        else:
            i += 1
    return inside


def comment_hits(diff):
    hits = []
    tracker = DocstringTracker(1)
    in_block = False
    for path, line_no, text, added in new_lines(diff):
        if text is None:
            tracker = DocstringTracker(line_no)
            in_block = False
            continue
        prefixes = comment_prefixes(path)
        if not prefixes:
            continue
        docstring = path.endswith(PYTHON_SUFFIXES) and tracker.opens_docstring(text)
        star = False
        if prefixes is C_STYLE_COMMENT_PREFIXES:
            star = in_block and text.lstrip().startswith("*")
            in_block = block_comment_after(text, in_block)
        if not added:
            continue
        if star or text.lstrip().startswith(prefixes):
            hits.append({"file": path, "line": line_no, "text": text.strip(), "markers": ["comment"]})
        elif docstring:
            hits.append({"file": path, "line": line_no, "text": text.strip(), "markers": ["docstring"]})
    return hits


NO_DEVIATION = ("none", "nodeviations")


def is_deviation(text):
    return re.sub(r"[\W_]+", "", text.lower()) not in NO_DEVIATION


def deviation_lines(notes):
    lines = []
    level = 0
    fence = None
    for line in notes.replace("\r\n", "\n").split("\n"):
        heading = HEADING_LINE.match(line)
        marks, text = heading.groups() if heading else ("", "")
        deeper = 0 < level < len(marks)
        starts = text.lower() == "deviations" and not deeper
        indent = len(line) - len(line.lstrip())
        if starts or (heading and fence is None):
            title = text if deeper else ""
            if not deeper:
                level = len(marks) if starts else 0
                fence = None
            bare = title != "" and is_deviation(title)
            if bare:
                lines.append(title)
            indents = []
        elif level and line.strip():
            fence = fence_after(line, fence)
            if bare:
                lines.pop()
                bare = False
            if indents and indent > indents[-1]:
                lines[-1] += " " + line.strip()
            elif is_deviation(line):
                lines.append(f"{title}: {line.strip()}" if title else line.strip())
                indents.append(indent)
    return lines


def kill_tree(proc):
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            **no_window(),
        )
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def run_gate_command(command, cwd, timeout, log_path, env=None):
    options = {"env": {**os.environ, **(env or {})}, **group_options()}
    log_path.parent.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    timed_out = False
    with open(log_path, "wb") as log:
        proc = subprocess.Popen(
            command,
            shell=True,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            **options,
        )
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            proc.wait()
            code = None
            timed_out = True
    seconds = round(time.monotonic() - start, 3)
    if timed_out:
        with open(log_path, "ab") as log:
            log.write(f"\n[lightjob] killed after the time limit of {timeout} s\n".encode("utf-8"))
    return {
        "command": command,
        "exit_code": code,
        "timed_out": timed_out,
        "seconds": seconds,
        "log": str(log_path),
        "log_sha256": sha256_file(log_path),
    }


def repeat_check(command, cwd, timeout, n, load, log_root, env, started=None):
    started = [] if started is None else started
    deadline = time.monotonic() + n * timeout
    runs = []
    try:
        for _ in range(load):
            started.append(subprocess.Popen([sys.executable, "-c", BUSY_LOOP], stdin=subprocess.PIPE,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **no_window()))
        for index in range(n):
            left = deadline - time.monotonic()
            if left <= 0:
                break
            runs.append(run_gate_command(command, cwd, min(timeout, left), log_root / f"repeat-{index + 1}.log", env))
    finally:
        for proc in started:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait()
            except OSError:
                pass
            try:
                proc.stdin.close()
            except OSError:
                pass
    failed = [number for number, run in enumerate(runs, start=1) if run["exit_code"] != 0]
    check = {"passed": not failed and len(runs) == n, "n": n, "load": load, "runs": len(runs), "failed": failed,
             "seconds": [run["seconds"] for run in runs], "command": command}
    if failed:
        check["detail"] = log_tail(runs[failed[0] - 1]["log"])
    elif len(runs) < n:
        check["detail"] = f"stopped after {n * timeout} s with {len(runs)} of {n} runs done"
    return check


def log_tail(path):
    return "\n".join(Path(path).read_text(encoding="utf-8", errors="replace").splitlines()[-20:])


def delivered_patches(tar_path):
    with tarfile.open(tar_path) as tar:
        members = sorted((m for m in tar.getmembers() if m.isfile()), key=lambda m: m.name)
        named = [(m.name.replace("\\", "/"), m) for m in members]
        return [(name, tar.extractfile(m).read()) for name, m in named
                if name.startswith("patches/") and name.endswith(".patch")]


def unpack_delivery(tar_path, dest):
    patches = []
    for index, (_, data) in enumerate(delivered_patches(tar_path)):
        target = dest / f"{index:04d}.patch"
        target.write_bytes(data)
        patches.append(target)
    with tarfile.open(tar_path) as tar:
        notes = [tar.extractfile(m).read() for m in tar.getmembers() if m.isfile() and m.name == "notes.md"]
    return patches, notes[-1].decode("utf-8", errors="replace") if notes else ""


def git_step(args, cwd, identity=()):
    proc = git([*identity, *args], cwd=cwd, check=False)
    step = {"command": "git " + " ".join(args), "exit_code": proc.returncode}
    if proc.returncode != 0:
        step["output"] = (proc.stdout + proc.stderr).strip()
    return step


def is_clone(path):
    if not (path / ".git").exists():
        return False
    top = git(["rev-parse", "--show-toplevel"], cwd=path, check=False)
    return top.returncode == 0 and Path(top.stdout.strip()).resolve() == path.resolve()


def fresh_clone(repo, commit, clone):
    cfg = git(["config", "--local", "--get", "core.autocrlf"], cwd=repo, check=False)
    autocrlf = cfg.stdout.strip() if cfg.returncode == 0 else ""
    args = ["clone", "--quiet", "--shared", "--no-checkout"]
    if autocrlf:
        args += ["-c", f"core.autocrlf={autocrlf}"]
    args += [repo, str(clone)]
    git(args, cwd=clone.parent)
    git(["checkout", "--quiet", "--force", "--detach", commit], cwd=clone)


def reset_warm_clone(clone, commit, keep):
    steps = [git_step(["am", "--abort"], clone, JUDGE_IDENTITY)]
    steps.append(git_step(["checkout", "--quiet", "--force", "--detach", commit], clone))
    clean = ["clean", "-ffdx", "--quiet"]
    for pattern in keep:
        clean += ["-e", pattern]
    steps.append(git_step(clean, clone))
    failed = [s for s in steps[1:] if s["exit_code"] != 0]
    if failed:
        raise LightjobError(
            f"cannot reset the warm clone {clone}: {failed[0]['command']} exited {failed[0]['exit_code']}: "
            f"{failed[0].get('output', '')}; remove {clone} and judge a new delivery"
        )
    return steps


def prepare_clone(job, gate, work, warm_root):
    if not gate.warm:
        clone = work / "clone"
        fresh_clone(job["repo"], job["commit"], clone)
        return clone, {"mode": "fresh", "reused": False, "path": str(clone), "reset": []}
    clone = warm_root / "clone"
    if is_clone(clone):
        reset = reset_warm_clone(clone, job["commit"], gate.keep)
        return clone, {"mode": "warm", "reused": True, "path": str(clone), "reset": reset, "keep": gate.keep}
    if clone.exists():
        raise LightjobError(f"{clone} exists but is not a git clone; remove it so the judge can make the warm clone")
    warm_root.mkdir(parents=True, exist_ok=True)
    fresh_clone(job["repo"], job["commit"], clone)
    return clone, {"mode": "warm", "reused": False, "path": str(clone), "reset": [], "keep": gate.keep}


def prepare_siblings(job, gate, clone, reused):
    records = []
    for sibling in gate.siblings:
        source = Path(sibling["path"])
        if not source.is_absolute():
            source = Path(job["repo"]) / source
        source = source.resolve()
        if not source.is_dir():
            raise LightjobError(f"sibling {sibling['name']}: {source} is not a directory")
        resolved = git(["rev-parse", "--verify", "--quiet", sibling["commit"] + "^{commit}"],
                       cwd=source, check=False)
        if resolved.returncode != 0:
            raise LightjobError(f"sibling {sibling['name']}: commit {sibling['commit']!r} does not exist in {source}")
        sha = resolved.stdout.strip()
        dest = clone.parent / sibling["name"]
        if reused and is_clone(dest):
            step = git_step(["checkout", "--quiet", "--force", "--detach", sha], dest)
            if step["exit_code"] != 0:
                raise LightjobError(f"sibling {sibling['name']}: cannot check out {sha} in {dest}: {step['output']}")
            cloned = False
        else:
            if dest.exists():
                raise LightjobError(f"sibling {sibling['name']}: {dest} exists but is not a git clone; remove it")
            fresh_clone(str(source), sha, dest)
            cloned = True
        head = git(["rev-parse", "HEAD"], cwd=dest).stdout.strip()
        records.append({"name": sibling["name"], "source": str(source), "commit": head,
                        "path": str(dest), "cloned": cloned})
    return records


def judge_delivery(job, delivery, spec_text, work_root, log_root, warm_root, mutant_cache=None, extra_logs=()):
    gate = parse_spec(spec_text)
    env = parse_env(spec_text)
    work_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f"{delivery['n']}-", dir=work_root))
    patch_dir = work / "patches"
    patch_dir.mkdir()
    patches, notes = unpack_delivery(delivery["tar"], patch_dir)
    evidence = parse_evidence(spec_text)
    clone, clone_record = prepare_clone(job, gate, work, warm_root)
    siblings = prepare_siblings(job, gate, clone, clone_record["reused"])

    checks = {}
    if not patches:
        applied = False
        detail = "the delivery holds no patches/*.patch file"
    else:
        am = git([*JUDGE_IDENTITY, "am", "--keep-cr", "--quiet", *[str(p) for p in patches]], cwd=clone, check=False)
        applied = am.returncode == 0
        detail = f"{len(patches)} patch(es) applied with git am" if applied else (am.stdout + am.stderr).strip()
        if not applied:
            git([*JUDGE_IDENTITY, "am", "--abort"], cwd=clone, check=False)
    checks["apply"] = {"passed": applied, "detail": detail, "clone": str(clone)}

    scope, commands, timeout = gate.scope, gate.commands, gate.timeout
    hits = []
    comments = []
    mutant_items = []
    if applied:
        names = git(["diff", "--name-only", "--no-renames", "-z", job["commit"], "HEAD"], cwd=clone).stdout
        paths = [p for p in names.split("\0") if p]
        outside = outside_scope(paths, scope)
        checks["scope"] = {"passed": not outside, "globs": scope, "paths": paths, "outside": outside}
        diff = delivery_diff(clone, job["commit"])
        results = [
            run_gate_command(cmd, clone, timeout, log_root / f"gate-{i + 1}.log", env)
            for i, cmd in enumerate(commands)
        ]
        passed = all(r["exit_code"] == 0 for r in results)
        checks["gate"] = {"passed": passed, "timeout": timeout, "env": sorted(env), "commands": results}
        holdout = job.get("holdout") or []
        if holdout:
            h_results = [
                run_gate_command(cmd, clone, timeout, log_root / f"holdout-{i + 1}.log", env)
                for i, cmd in enumerate(holdout)
            ]
            checks["holdout"] = {"passed": all(r["exit_code"] == 0 for r in h_results), "timeout": timeout,
                                 "commands": h_results}
        if passed and gate.repeat:
            checks["repeat"] = repeat_check(commands[-1], clone, timeout, gate.repeat, gate.load, log_root, env)
        if gate.max_diff is not None:
            stats = diff_stats(diff)
            diff_check = {"passed": stats["total"] <= gate.max_diff, "max": gate.max_diff, **stats}
            if stats["total"] > gate.max_diff:
                diff_check["detail"] = (
                    f"diff changed {stats['total']} line(s) (+{stats['added']}/-{stats['removed']}), "
                    f"exceeding max-diff {gate.max_diff}"
                )
            checks["diff"] = diff_check
        hits = shortcut_hits(diff)
        if not gate.comments_allowed:
            comments = comment_hits(diff)
        if gate.mutants is not None and (not checks["scope"]["passed"] or not checks["gate"]["passed"]):
            checks["mutants"] = {"passed": True, "skipped": "scope or gate failed", "n": gate.mutants, "made": 0}
        elif gate.mutants == "cargo":
            checks["mutants"], mutant_items = cargomutants.cargo_check(clone, diff, gate, env, work, log_root,
                                                                       cache_path=mutant_cache)
        elif gate.mutants is not None:
            checks["mutants"], mutant_items = mutants.mutation_check(clone, diff, gate, env, work, log_root,
                                                                     mutant_cache)
    else:
        not_run = "not run: the patches did not apply"
        tail = "\n".join(detail.splitlines()[-20:])
        checks["scope"] = {"passed": False, "detail": not_run, "globs": scope}
        checks["gate"] = {"passed": False, "detail": f"{not_run}\n{tail}", "timeout": timeout, "commands": []}
        if job.get("holdout"):
            checks["holdout"] = {"passed": False, "detail": not_run, "timeout": timeout, "commands": []}
        if gate.mutants is not None:
            checks["mutants"] = {"passed": False, "detail": not_run, "n": gate.mutants}
        if gate.max_diff is not None:
            checks["diff"] = {"passed": False, "detail": not_run, "max": gate.max_diff}

    evidence_items = []
    if evidence is not None:
        checks["evidence"], evidence_items = evidence_check(delivery["tar"], evidence, delivery["files"])
    items = [{"kind": "shortcut", **hit} for hit in hits]
    items += [{"kind": "comment", **hit} for hit in comments]
    items += mutant_items
    for line in deviation_lines(notes):
        refs = deviation_refs(line)
        items.append({"kind": "deviation", "file": "notes.md", "text": line, "refs": refs,
                      "unreferenced": not refs})
    timing_nums = [str(c["seconds"]) for c in checks["gate"].get("commands", []) if "seconds" in c]
    timing_nums += [str(c["seconds"]) for c in checks.get("holdout", {}).get("commands", []) if "seconds" in c]
    timing_nums += [str(s) for s in checks.get("repeat", {}).get("seconds", [])]
    items += numbers.number_items(notes, numbers.read_delivered_log(delivery["tar"]), numbers.read_judge_logs(log_root),
                                  " ".join(timing_nums), *extra_logs)
    items += evidence_items
    for index, item in enumerate(items, start=1):
        item["id"] = f"item-{index}"
    return {"checks": checks, "open_items": items, "work": str(work), "clone": clone_record,
            "siblings": siblings}
