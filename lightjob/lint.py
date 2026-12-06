import fnmatch
import re
import shlex
import subprocess
import threading
from pathlib import PurePosixPath

from . import context, judge
from .store import LightjobError

BLOB_LIMIT = 1024 * 1024
BINARY_PROBE = 8192
FILE_CAP = 5
VAGUE_WORDS = ("slow", "smooth", "nice", "good", "better", "robust", "properly", "appropriate", "reasonable",
               "simple", "easy", "user-friendly", "mooi", "snel", "goed")
VAGUE = re.compile(r"(?<!\w)(" + "|".join(re.escape(word) for word in VAGUE_WORDS) + r")(?!\w)", re.I)
CODE_SPAN = re.compile(r"`([^`\n]*)`")
DIGIT = re.compile(r"[0-9]")
QUOTED = re.compile(r"'([^']+)'|\"([^\"]+)\"")
BLOCK_NAME = re.compile(r"```(lightjob-[a-z]+)")
SECTIONS = {"Requirements": "R", "Edge cases": "E"}
SKIP_STEMS = {"lib", "main", "mod", "__init__"}
RUST_TEST = judge.glob_regex("**/tests/*.rs")
SEPARATORS = ("&&", ";")
CARGO_NONE = ("--lib", "--bins", "--doc")
CARGO_ALL = ("--tests", "--all-targets")
UNITTEST_VALUES = {"-s": "start", "--start-directory": "start", "-p": "pattern", "--pattern": "pattern",
                   "-t": "top", "--top-level-directory": "top", "-k": "k", "--durations": "durations"}


def spec_faults(repo, commit, text):
    checks = (judge.parse_spec, judge.check_brief, judge.parse_evidence,
              lambda t: context.context_items(repo, commit, context.parse_context(t) or []))
    faults = []
    for check in checks:
        try:
            check(text)
        except LightjobError as exc:
            faults.append(str(exc))
    return faults


class Tree:
    def __init__(self, repo, commit):
        self.repo = repo
        self.commit = commit
        self.sizes = {}
        self.cache = {}
        self.process = None
        listing = subprocess.run(["git", "ls-tree", "-r", "-z", "-l", commit], cwd=repo,
                                 stdin=subprocess.DEVNULL, capture_output=True)
        if listing.returncode != 0:
            raise LightjobError(f"cannot list commit {commit}: {listing.stderr.decode(errors='replace').strip()}")
        for entry in listing.stdout.split(b"\0"):
            meta, _, raw = entry.partition(b"\t")
            fields = meta.split()
            if len(fields) == 4 and fields[1] == b"blob":
                self.sizes[raw.decode("utf-8", "surrogateescape")] = int(fields[3])
        self.paths = sorted(self.sizes)
        self.names = set(self.paths) | {PurePosixPath(path).name for path in self.paths}

    def fetch(self, paths):
        if self.process is None:
            self.process = subprocess.Popen(["git", "cat-file", "--batch"], cwd=self.repo, stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        prefix = self.commit.encode("ascii") + b":"
        requests = b"".join(prefix + path.encode("utf-8", "surrogateescape") + b"\n" for path in paths)
        writer = threading.Thread(target=self._write, args=(requests,))
        writer.start()
        blobs = {}
        for path in paths:
            header = self.process.stdout.readline()
            if header.endswith(b" missing\n"):
                continue
            blobs[path] = self.process.stdout.read(int(header.split()[2]))
            self.process.stdout.read(1)
        writer.join()
        return blobs

    def _write(self, data):
        self.process.stdin.write(data)
        self.process.stdin.flush()

    def read(self, paths):
        wanted = [p for p in dict.fromkeys(paths)
                  if p not in self.cache and self.sizes.get(p, BLOB_LIMIT + 1) <= BLOB_LIMIT and "\n" not in p]
        if wanted:
            blobs = self.fetch(wanted)
            for path in wanted:
                data = blobs.get(path, b"\0")
                binary = b"\0" in data[:BINARY_PROBE]
                self.cache[path] = None if binary else data.decode("utf-8", "replace").replace("\r\n", "\n")
        return {path: self.cache[path] for path in paths if self.cache.get(path) is not None}

    def close(self):
        if self.process is not None:
            self.process.stdin.close()
            self.process.stdout.close()
            self.process.wait()


def lint(repo, commit, rel, data):
    tree = Tree(repo, commit)
    try:
        return warnings(tree, rel, data)
    finally:
        tree.close()


def warning(code, line, text, hint, **extra):
    return {"code": code, "line": line, "text": text, "hint": hint, **extra}


def spec_rows(text):
    rows = []
    fenced = False
    for number, line in enumerate(text.split("\n"), start=1):
        fence = judge.FENCE_LINE.match(line) is not None
        fenced = fenced != fence
        rows.append((number, line, fenced or fence))
    return rows


def spec_items(rows):
    items = []
    letter = None
    current = None
    for number, line, fenced in rows:
        if fenced:
            continue
        heading = judge.HEADING_LINE.match(line)
        if heading:
            letter = SECTIONS.get(heading.group(2)) if heading.group(1) == "##" else None
            current = None
            continue
        if letter is None:
            continue
        start = re.match(letter + r"([0-9]+):\s+(\S.*)", line.strip())
        if start:
            current = {"id": letter + start.group(1), "line": number, "text": start.group(2).strip()}
            items.append(current)
        elif current is not None and line.strip():
            current["text"] += "\n" + line.strip()
    return items


def word(name):
    return re.compile(r"(?<!\w)" + re.escape(name) + r"(?!\w)")


def fault_line(rows, message):
    for single, double in QUOTED.findall(message):
        for number, line, _ in rows:
            if (single or double) in line:
                return number
    block = BLOCK_NAME.search(message)
    for number, line, _ in rows:
        if block and line.strip().startswith("```" + block.group(1)):
            return number
    return 1


def vague_warnings(items):
    found = []
    for item in items:
        words = sorted({match.group(1).lower() for match in VAGUE.finditer(CODE_SPAN.sub(" ", item["text"]))})
        if words and not DIGIT.search(judge.ITEM_REF.sub(" ", item["text"])):
            found.append(warning("vague", item["line"], item["id"] + ": " + item["text"].split("\n")[0],
                                 f"{', '.join(words)} cannot be checked; replace it with a number, an exact "
                                 "output or a command that decides it"))
    return found


def ref_warnings(rows, items):
    defined = {item["id"] for item in items}
    found = []
    for number, line, fenced in rows:
        missing = [ref for ref in dict.fromkeys(judge.ITEM_REF.findall(line)) if ref not in defined]
        if missing and not fenced:
            found.append(warning("ref", number, line.strip(),
                                 f"the spec defines no {', '.join(missing)}; define it under ## Requirements or "
                                 "## Edge cases, or correct the reference"))
    return found


def subcommands(command):
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        tokens = command.split()
    parts = [[]]
    for token in tokens:
        if token in SEPARATORS:
            parts.append([])
        elif token.endswith(";"):
            parts[-1].append(token[:-1])
            parts.append([])
        else:
            parts[-1].append(token)
    return [part for part in parts if part]


def cargo_runs(tokens, stem):
    names = [PurePosixPath(token.replace("\\", "/")).stem for token in tokens]
    if "cargo" not in names:
        return False
    after = tokens[names.index("cargo") + 1:]
    at = next((i for i, token in enumerate(after) if not token.startswith(("-", "+"))), None)
    if at is None or after[at] != "test":
        return False
    args = after[at + 1:]
    if "--" in args:
        args = args[:args.index("--")]
    named = [args[i + 1] for i in range(len(args) - 1) if args[i] == "--test"]
    named += [arg[len("--test="):] for arg in args if arg.startswith("--test=")]
    if named:
        return stem in named
    if any(arg in CARGO_ALL for arg in args):
        return True
    return not any(arg in CARGO_NONE for arg in args)


def module_of(name):
    if name.endswith(".py"):
        return str(PurePosixPath(name[:-3].replace("\\", "/"))).replace("/", ".")
    return name


def unittest_runs(tokens, path):
    at = next((i for i in range(len(tokens) - 1) if tokens[i:i + 2] == ["-m", "unittest"]), None)
    if at is None:
        return False
    args = tokens[at + 2:]
    options = {}
    positional = []
    i = 0
    while i < len(args):
        key, sep, value = args[i].partition("=")
        if key in UNITTEST_VALUES and sep:
            options[UNITTEST_VALUES[key]] = value
        elif args[i] in UNITTEST_VALUES and i + 1 < len(args):
            options[UNITTEST_VALUES[args[i]]] = args[i + 1]
            i += 1
        elif not args[i].startswith("-"):
            positional.append(args[i])
        i += 1
    if not positional or positional[0] == "discover":
        rest = positional[1:]
        start = str(PurePosixPath(options.get("start", rest[0] if rest else ".").replace("\\", "/")))
        pattern = options.get("pattern", rest[1] if len(rest) > 1 else "test*.py")
        inside = start == "." or path.startswith(start + "/")
        return inside and fnmatch.fnmatchcase(PurePosixPath(path).name, pattern)
    module = module_of(path)
    return any(module_of(arg) == module or module_of(arg).startswith(module + ".") for arg in positional)


def is_test_file(path):
    parts = path.split("/")
    python = fnmatch.fnmatchcase(parts[-1], "test_*.py") and "tests" in parts[:-1]
    return python or RUST_TEST.match(path) is not None


def runs(commands, path):
    for command in commands:
        for tokens in subcommands(command):
            if cargo_runs(tokens, PurePosixPath(path).stem) if path.endswith(".rs") else unittest_runs(tokens, path):
                return True
    return False


def untested_warnings(tree, rows, scope, commands):
    stems = {PurePosixPath(path).stem for path in tree.paths if any(r.match(path) for r in scope)} - SKIP_STEMS
    line = next((number for number, text, _ in rows if text.strip().startswith("```lightjob-gate")), 1)
    tests = [path for path in tree.paths if is_test_file(path)]
    texts = tree.read(tests)
    found = []
    for path in tests:
        text = texts.get(path, "")
        named = sorted(stem for stem in stems if stem in text and word(stem).search(text))
        if named and not runs(commands, path):
            found.append(warning("untested", line, path,
                                 f"{path} names {', '.join(named)} from the scope, but no gate command runs it; "
                                 "add a gate command that runs it, or say why it cannot break"))
    return found


def is_name(name, files):
    shaped = "::" in name or "_" in name or (any(c.islower() for c in name) and any(c.isupper() for c in name))
    return shaped and len(name) >= 4 and "/" not in name and " " not in name and name not in files


def outside_warnings(tree, rows, scope, rel):
    first = {}
    for number, line, fenced in rows:
        for name in CODE_SPAN.findall(line):
            if not fenced and is_name(name, tree.names):
                first.setdefault(name, number)
    if not first:
        return []
    paths = [p for p in tree.paths
             if p != rel and not p.startswith("docs/") and not any(r.match(p) for r in scope)]
    texts = tree.read(paths)
    found = []
    for name, number in first.items():
        pattern = word(name)
        files = [path for path in paths if name in texts.get(path, "") and pattern.search(texts[path])]
        if files:
            found.append(warning("outside", number, name,
                                 f"{name} is used outside the scope; add those files to the scope, or say in the "
                                 "spec why they need no change", files=files[:FILE_CAP]))
    return found


def warnings(tree, rel, data):
    text = data.decode("utf-8", "replace").replace("\r\n", "\n")
    rows = spec_rows(text)
    found = []
    if tree.read([rel]).get(rel) != text:
        found.append(warning("uncommitted", 1, rel, "commit the spec and lint that commit; these warnings are "
                                                    "about the text on disk"))
    faults = spec_faults(tree.repo, tree.commit, text)
    found += [warning("invalid", fault_line(rows, fault), fault, "job_post refuses this spec until it is fixed")
              for fault in faults]
    items = spec_items(rows)
    found += vague_warnings(items) + ref_warnings(rows, items)
    scope = [judge.glob_regex(glob) for glob in judge.fenced_block(text, "lightjob-scope") or []]
    try:
        commands = judge.parse_spec(text).commands
    except LightjobError:
        commands = None
    if commands is not None:
        found += untested_warnings(tree, rows, scope, commands)
    found += outside_warnings(tree, rows, scope, rel)
    return sorted(found, key=lambda item: item["line"])
