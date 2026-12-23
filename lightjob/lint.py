import fnmatch
import re
import subprocess
import threading
from pathlib import Path, PurePosixPath

from . import context, judge, mutants, mutharness
from .store import LightjobError

BLOB_LIMIT = 1024 * 1024
BINARY_PROBE = 8192
FILE_CAP = 5
SIZE_RS_LINES = 600
SIZE_MAX_DIFF = 1000
VAGUE_WORDS = ("slow", "smooth", "nice", "good", "better", "robust", "properly", "appropriate", "reasonable",
               "simple", "easy", "user-friendly", "mooi", "snel", "goed")
VAGUE = re.compile(r"(?<!\w)(" + "|".join(re.escape(word) for word in VAGUE_WORDS) + r")(?!\w)", re.I)
CODE_SPAN = re.compile(r"`([^`\n]*)`")
DIGIT = re.compile(r"[0-9]")
QUOTED = re.compile(r"'([^']+)'|\"([^\"]+)\"")
BLOCK_NAME = re.compile(r"```(lightjob-[a-z]+)")
SIBLING_FAULT = re.compile(r"sibling ([^:\s]+): ")
SECTIONS = {"Requirements": "R", "Edge cases": "E"}
SKIP_STEMS = {"lib", "main", "mod", "__init__"}
RUST_TEST = judge.glob_regex("**/tests/*.rs")
SEPARATORS = ("&&", ";")
CARGO_NONE = ("--lib", "--bins", "--doc")
CARGO_ALL = ("--tests", "--all-targets")
JS_SUFFIXES = (".test.js", ".spec.js")
NAME_JOIN = re.compile(r"[A-Za-z0-9]_[A-Za-z0-9]")
NAME_CASE = re.compile(r"[a-z][A-Z]")
ENUM_PREFIX = re.compile(r"[^_]{3,}_")
RUST_CHAR = re.compile(r"'(?:\\.[^'\n]{0,8}|[^'\\\n])'")
STRING_LITERAL = re.compile(r"[rbfuRBFU]{0,2}(\"\"\"|'''|\"|'|`)[^\"'`]*\1")
NUMBER_LITERAL = re.compile(r"-?(?:[0-9][0-9_]*(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?[a-z0-9]*")
ASSERT_CALL = re.compile(r"(?<![\w$])(?:assertEqual|assert_eq!|assert\.equal|assert\.deepEqual|assert\.strictEqual)\s*\("
                         r"|\.(?:toEqual|toBe)\s*\(")
PY_TEST = re.compile(r"^([ \t]*)(?:async[ \t]+)?def[ \t]+test\w*", re.M)
TRIPLE = ('"""', "'''")
QUOTES = ('"', "'", "`") + TRIPLE
JS_TEST = re.compile(r"(?<![\w.$])(?:test|it)\s*\(")
UNITTEST_VALUES = {"-s": "start", "--start-directory": "start", "-p": "pattern", "--pattern": "pattern",
                   "-t": "top", "--top-level-directory": "top", "-k": "k", "--durations": "durations"}
PY_DECL = re.compile(r"^\s*(async\s+def|def|class)\s+([A-Za-z_][A-Za-z0-9_]*)")
PY_ASSIGN = re.compile(r"^\s*((?:[A-Za-z_][A-Za-z0-9_]*\s*=(?!=)\s*)+)")
BRACE_FN = re.compile(
    r"^\s*(?:(?:pub(?:\s*\([^)]*\))?|export|default|async|unsafe|const|extern(?:\s+\"[^\"]*\")?)\s+)*"
    r"(?:fn|function)\s*\*?\s*([A-Za-z_][A-Za-z0-9_]*)\b"
)
BRACE_ITEM = re.compile(
    r"^\s*(?:(?:pub(?:\s*\([^)]*\))?|export|default|unsafe|declare)\s+)*"
    r"(?:struct|enum|const|static(?:\s+mut)?|trait|type|class)\s+([A-Za-z_][A-Za-z0-9_]*)\b"
)
BRACE_FIELD = re.compile(r"^\s*(?:pub(?:\s*\([^)]*\))?\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*:(?!:)\s*\S")
BRACE_VARIANT = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?:=(?!=)|,|\([^;{}]*\)\s*,?\s*$|\{)")


def spec_faults(repo, commit, text):
    checks = (judge.parse_spec, judge.check_brief, judge.parse_evidence, judge.parse_merge, judge.parse_env,
              lambda t: context.context_items(repo, commit, context.parse_context(t) or []))
    faults = []
    for check in checks:
        try:
            check(text)
        except LightjobError as exc:
            faults.append(str(exc))
    return faults + sibling_faults(repo, text)


def sibling_faults(repo, text):
    try:
        siblings = judge.parse_spec(text).siblings
    except LightjobError:
        return []
    faults = []
    for sibling in siblings:
        name, commit = sibling["name"], sibling["commit"]
        source = (Path(repo) / sibling["path"]).resolve()
        if not source.is_dir():
            faults.append(f"sibling {name}: {source} is not a directory")
        elif judge.git(["rev-parse", "--verify", "--quiet", commit + "^{commit}"], source, check=False).returncode:
            faults.append(f"sibling {name}: commit {commit!r} does not exist in {source}")
    return faults


class Tree:
    def __init__(self, repo, commit):
        self.repo = repo
        self.commit = commit
        self.sizes = {}
        self.cache = {}
        self.process = None
        listing = subprocess.run(["git", "ls-tree", "-r", "-z", "-l", commit], cwd=repo,
                                 stdin=subprocess.DEVNULL, capture_output=True, **judge.no_window())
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
                                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **judge.no_window())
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
                self.cache[path] = None if binary else data.decode("utf-8-sig", "replace").replace("\r\n", "\n")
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
    sibling = SIBLING_FAULT.match(message)
    option = sibling and gate_option_line(rows, "sibling", sibling.group(1) + "=")
    if option:
        return option[0]
    block = BLOCK_NAME.search(message)
    fence = next((at for at, row in enumerate(rows) if block and row[1].startswith("```" + block.group(1))), None)
    for single, double in QUOTED.findall(message):
        for number, line, _ in rows[fence:]:
            if (single or double) in line:
                return number
    return rows[fence][0] if fence else 1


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
        tokens = judge.split_command(command)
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


def pytest_args(tokens):
    if tokens and mutants.PYTEST_NAMES.fullmatch(mutants.basename_of(tokens[0])):
        return tokens[1:]
    at = next((i for i in range(1, len(tokens) - 1) if tokens[i:i + 2] == ["-m", "pytest"]), None)
    return None if at is None else tokens[at + 2:]


def pytest_selects(arg, path):
    name, node, _ = arg.partition("::")
    target = PurePosixPath(name.replace("\\", "/"))
    file = PurePosixPath(path)
    return target == file or not node and target in file.parents


def pytest_runs(tokens, path):
    args = pytest_args(tokens)
    if args is None:
        return False
    positional = [arg for before, arg in zip(["", *args], args)
                  if before not in mutharness.PYTEST_VALUE_FLAGS and not arg.startswith("-")]
    return not positional or any(pytest_selects(arg, path) for arg in positional)


def is_test_file(path):
    parts = path.split("/")
    python = fnmatch.fnmatchcase(parts[-1], "test_*.py") and "tests" in parts[:-1]
    script = parts[-1].endswith(JS_SUFFIXES) or parts[-1].endswith(".js") and bool({"test", "tests"} & set(parts[:-1]))
    return python or script or RUST_TEST.match(path) is not None


def node_runs(tokens, path):
    names = [PurePosixPath(token.replace("\\", "/")).stem for token in tokens]
    if "npm" in names:
        after = [token for token in tokens[names.index("npm") + 1:] if not token.startswith("-")]
        return after[:1] in (["test"], ["t"]) or after[:2] == ["run", "test"]
    if "node" not in names or "--test" not in tokens:
        return False
    targets = [token.replace("\\", "/").removeprefix("./").rstrip("/")
               for token in tokens[names.index("node") + 1:] if not token.startswith("-")]
    return not targets or any(path == target or path.startswith(target + "/") or fnmatch.fnmatchcase(path, target)
                              for target in targets)


def runs(commands, path):
    for command in commands:
        for tokens in subcommands(command):
            if path.endswith(".js"):
                ran = node_runs(tokens, path)
            elif path.endswith(".rs"):
                ran = cargo_runs(tokens, PurePosixPath(path).stem)
            else:
                ran = unittest_runs(tokens, path) or pytest_runs(tokens, path)
            if ran:
                return True
    return False


def untested_warnings(tree, rows, scope, commands):
    stems = {PurePosixPath(path).stem for path in tree.paths if any(r.match(path) for r in scope)} - SKIP_STEMS
    line = next(number for number, text, _ in rows if text.startswith("```lightjob-gate"))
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
    shaped = "::" in name or NAME_JOIN.search(name) is not None or NAME_CASE.search(name) is not None
    return shaped and len(name) >= 4 and "/" not in name and " " not in name and name not in files


def spec_names(tree, rows):
    first = {}
    for number, line, fenced in rows:
        for name in CODE_SPAN.findall(line):
            if not fenced and is_name(name, tree.names):
                first.setdefault(name, number)
    return first


def context_names(text):
    names = set()
    for ref in context.parse_context(text) or []:
        symbol = ref.partition("#")[2]
        names |= {symbol, re.split(r"\.|::", symbol)[-1]} if symbol else set()
    return names


def base_name(name):
    return re.split(r"[(\[]", name)[0]


def declared_names(snippet, path):
    lang = PurePosixPath(path).suffix[1:]
    lines = mask(snippet, lang).split("\n")
    names = set()
    skip_until = 0
    if lang == "py":
        for index, line in enumerate(lines):
            if index < skip_until:
                continue
            found = PY_DECL.match(line)
            if found:
                names.add(found.group(2))
                if found.group(1) != "class":
                    skip_until = context.python_end(lines, index)
            elif (assigned := PY_ASSIGN.match(line)):
                names.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", assigned.group(1)))
    else:
        for index, line in enumerate(lines):
            if index < skip_until:
                continue
            found = BRACE_FN.match(line)
            if found:
                names.add(found.group(1))
                skip_until = context.brace_end(lines, index)
            elif (found := BRACE_ITEM.match(line) or BRACE_FIELD.match(line) or BRACE_VARIANT.match(line)):
                names.add(found.group(1))
    return names


def context_read_names(tree, text):
    names = context_names(text)
    refs = context.parse_context(text) or []
    parsed = []
    for ref in refs:
        ranged = context.RANGE.fullmatch(ref)
        named = context.NAMED.fullmatch(ref)
        if ranged is not None:
            parsed.append(("range", ranged.group("path"), int(ranged.group("start")), int(ranged.group("end")), ref))
        elif named is not None:
            parsed.append(("named", named.group("path"), named.group("name"), None, ref))
    if not parsed:
        return names
    texts = tree.read(list(dict.fromkeys(item[1] for item in parsed)))
    for kind, path, first, second, ref in parsed:
        if path not in texts:
            continue
        lines = texts[path].splitlines()
        if kind == "range":
            if 1 <= first <= second <= len(lines):
                names |= declared_names("\n".join(lines[first - 1:second]), path)
        else:
            try:
                start, end = context.definition(lines, path, first, ref)
            except LightjobError:
                continue
            names |= declared_names("\n".join(lines[start - 1:end]), path)
            if path.endswith(".rs") and re.search(r"\b(?:struct|enum)\s+" + re.escape(first) + r"\b", lines[start - 1]):
                masked = mask(texts[path], "rs").splitlines()
                impl_pat = re.compile(r"^\s*impl(?:\s*<[^>]*>)?\s+" + re.escape(first) + r"\b")
                for index, line in enumerate(masked):
                    if impl_pat.match(line):
                        impl_end = context.brace_end(masked, index)
                        names |= declared_names("\n".join(lines[index:impl_end]), path)
    return names


def is_read(name, read):
    base = base_name(name)
    if name in read or base in read:
        return True
    if "::" in base:
        parts = base.split("::")
        if parts[0] in read or parts[-1] in read:
            return True
    if "." in base and base.split(".")[-1] in read:
        return True
    return False


def mask(text, lang):
    out = list(text)
    comment = "#" if lang == "py" else "//"
    i = 0
    while i < len(text):
        if text.startswith(comment, i):
            end = text.find("\n", i)
            end = len(text) if end < 0 else end
            out[i:end] = " " * (end - i)
            i = end
            continue
        quote = text[i:i + 3] if lang == "py" and text[i:i + 3] in TRIPLE else text[i]
        if lang == "rs" and quote == "'" and RUST_CHAR.match(text, i) is None:
            quote = ""
        if quote in QUOTES:
            stop = string_end(text, i + len(quote), quote)
            for j in range(i + len(quote), stop):
                out[j] = "\n" if text[j] == "\n" else "s"
            i = stop + (len(quote) if text.startswith(quote, stop) else 0)
            continue
        i += 1
    return "".join(out)


def string_end(text, i, quote):
    while i < len(text) and not text.startswith(quote, i):
        if text[i] == "\n" and quote in "'\"":
            return i
        i += 2 if text[i] == "\\" else 1
    return min(i, len(text))


def closing(masked, i):
    depth = 0
    for j in range(i, len(masked)):
        if masked[j] in "([{":
            depth += 1
        elif masked[j] in ")]}":
            depth -= 1
            if depth == 0:
                return j
    return len(masked) - 1


def split_args(masked):
    args = []
    depth = 0
    start = 0
    for j, char in enumerate(masked):
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == "," and depth == 0:
            args.append(masked[start:j])
            start = j + 1
    return args + [masked[start:]]


def is_literal(arg):
    arg = arg.strip().removeprefix("&").removeprefix("vec!")
    if not arg:
        return False
    if arg[0] in "[{(":
        whole = closing(arg, 0) == len(arg) - 1
        return whole and (arg[0] != "(" or len(split_args(arg[1:-1])) > 1)
    return STRING_LITERAL.fullmatch(arg) is not None or NUMBER_LITERAL.fullmatch(arg) is not None


def asserts_literal(masked):
    for found in ASSERT_CALL.finditer(masked):
        paren = found.end() - 1
        if any(is_literal(arg) for arg in split_args(masked[paren + 1:closing(masked, paren)])):
            return True
    return False


def test_spans(masked, lang):
    if lang == "py":
        spans = []
        for found in PY_TEST.finditer(masked):
            indent = len(found.group(1))
            end = len(masked)
            for line in re.finditer(r"\n([ \t]*)(\S)", masked[found.end():]):
                if len(line.group(1)) <= indent:
                    end = found.end() + line.start()
                    break
            spans.append((found.start(), end))
        return spans
    if lang == "rs":
        spans = []
        for found in re.finditer(r"#\[test\]", masked):
            body = masked.find("{", found.end())
            spans.append((found.start(), len(masked) if body < 0 else closing(masked, body) + 1))
        return spans
    return [(found.start(), closing(masked, found.end() - 1) + 1) for found in JS_TEST.finditer(masked)]


def pinning_bodies(text, path):
    lang = PurePosixPath(path).suffix[1:]
    masked = mask(text, lang)
    return [masked[start:end] for start, end in test_spans(masked, lang) if asserts_literal(masked[start:end])]


def named_in_items(items, path):
    pattern = re.compile(r"(?<![\w/.])" + re.escape(path) + r"(?![\w/])")
    return any(pattern.search(item["text"]) for item in items)


def code_warnings(code, name, number, files, scope, hint):
    found = []
    for inside, advice in ((False, "add it to the scope"), (True, "allow that test to change in the requirements")):
        group = [path for path in files if any(r.match(path) for r in scope) == inside]
        if group:
            found.append(warning(code, number, name, f"{hint}; {advice}", files=group[:FILE_CAP]))
    return found


def pinned_warnings(tree, names, scope, commands, items, read):
    tests = [path for path in tree.paths if is_test_file(path) and runs(commands, path)
             and not named_in_items(items, path)]
    texts = tree.read(tests)
    bodies = {path: pinning_bodies(text, path) for path, text in texts.items()}
    found = []
    for name, number in names.items():
        if is_read(name, read):
            continue
        pattern = word(name)
        files = [path for path, chunks in bodies.items() if any(pattern.search(chunk) for chunk in chunks)]
        found += code_warnings("pinned", name, number, files, scope,
                               f"{name} is compared to a literal in a test the gate runs")
    return found


def bracket_groups(masked):
    groups = []
    stack = []
    for at, char in enumerate(masked):
        if char == "[":
            stack.append(at)
        elif char == "]" and stack:
            groups.append((stack.pop(), at + 1))
    return groups


def listing_groups(text, path):
    masked = mask(text, PurePosixPath(path).suffix[1:])
    return text.split("\n") + [text[start:end] for start, end in bracket_groups(masked)]


def enumeration_warnings(tree, names, scope, rel, items):
    paths = [path for path in tree.paths if path != rel and not path.startswith("docs/")]
    texts = tree.read(paths)
    known = {}

    def occurs(name):
        if name not in known:
            pattern = word(name)
            known[name] = any(name in text and pattern.search(text) for text in texts.values())
        return known[name]

    tests = [path for path in texts if is_test_file(path) and not named_in_items(items, path)]
    groups = {}
    found = []
    for name, number in names.items():
        base = base_name(name)
        prefix = ENUM_PREFIX.match(base)
        if prefix is None or occurs(base):
            continue
        sibling = re.compile(r"(?<!\w)" + re.escape(prefix.group(0)) + r"\w+")
        files = []
        for path in tests:
            if path not in groups:
                groups[path] = listing_groups(texts[path], path)
            if any(len(set(sibling.findall(group))) >= 3 for group in groups[path]):
                files.append(path)
        found += code_warnings("enumeration", name, number, files, scope,
                               f"{name} is new, and a test lists the {prefix.group(0)} names one by one")
    return found


def option_warnings(rows):
    found, block = [], None
    for number, line, _ in rows:
        if judge.FENCE_LINE.match(line):
            block = None if block else line.strip().strip("`").strip()
            continue
        head = re.match(r"\s*(" + "|".join(map(re.escape, judge.GATE_OPTIONS)) + r")(\s+|=)(\S.*)", line)
        if block == "lightjob-gate" and head:
            found.append(warning("option", number, line.strip(),
                                 f"this runs as a command; write `{head.group(1)}: {head.group(3)}` for the gate option"))
    return found


def gate_option_line(rows, key, value=""):
    block = None
    pattern = re.compile(r"\s*" + re.escape(key) + r":\s*" + re.escape(value))
    for number, line, _ in rows:
        if judge.FENCE_LINE.match(line):
            block = None if block else line.strip().strip("`").strip()
        elif block == "lightjob-gate" and pattern.match(line):
            return number, line.strip()


def size_warnings(tree, rows, scope, gate):
    found = []
    if gate.mutants == "cargo":
        rs_files = [path for path in tree.paths
                    if path.endswith(".rs") and not is_test_file(path) and any(r.match(path) for r in scope)]
        total = sum(len(text.splitlines()) for text in tree.read(rs_files).values())
        if total > SIZE_RS_LINES:
            number, line = gate_option_line(rows, "mutants")
            found.append(warning("size", number, line,
                                 f"scope covers {total} Rust lines (over {SIZE_RS_LINES}); split the scope or raise "
                                 "mutants-budget"))
    if gate.max_diff is not None and gate.max_diff > SIZE_MAX_DIFF:
        number, line = gate_option_line(rows, "max-diff")
        found.append(warning("size", number, line,
                             f"max-diff is {gate.max_diff}, which exceeds {SIZE_MAX_DIFF} lines; consider splitting "
                             "the job"))
    return found


def warnings(tree, rel, data):
    text = data.decode("utf-8-sig", "replace").replace("\r\n", "\n")
    rows = spec_rows(text)
    found = []
    if tree.read([rel]).get(rel) != text:
        found.append(warning("uncommitted", 1, rel, "commit the spec and lint that commit; these warnings are "
                                                    "about the text on disk"))
    faults = spec_faults(tree.repo, tree.commit, text)
    found += [warning("invalid", fault_line(rows, fault), fault, "job_post refuses this spec until it is fixed")
              for fault in faults]
    items = spec_items(rows)
    found += vague_warnings(items) + ref_warnings(rows, items) + option_warnings(rows)
    scope = [judge.glob_regex(glob) for glob in judge.fenced_block(text, "lightjob-scope") or []]
    try:
        gate = judge.parse_spec(text)
    except LightjobError:
        gate = None
    if gate is not None:
        found += untested_warnings(tree, rows, scope, gate.commands)
        found += size_warnings(tree, rows, scope, gate)
    names = spec_names(tree, rows)
    if gate is not None:
        found += pinned_warnings(tree, names, scope, gate.commands, items, context_read_names(tree, text))
    if names:
        found += enumeration_warnings(tree, names, scope, rel, items)
    return sorted(found, key=lambda item: item["line"])
