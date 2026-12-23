import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import accumulate
from pathlib import Path

from . import judge
from .store import read_json, write_json

HARNESS = Path(__file__).resolve().with_name("mutharness.py")
IMPORT = "<import>"
MIN_MUTANTS = 1
MAX_MUTANTS = 100
MIN_BUDGET = 1
MAX_BUDGET = 600
COMPARE_SWAPS = {
    ast.Lt: ("<", "<="),
    ast.LtE: ("<=", "<"),
    ast.Gt: (">", ">="),
    ast.GtE: (">=", ">"),
    ast.Eq: ("==", "!="),
    ast.NotEq: ("!=", "=="),
}
BOOL_SWAPS = {ast.And: ("and", "or"), ast.Or: ("or", "and")}
RANK = {"compare": 0, "boolop": 1, "not": 2, "bool": 3, "int": 4, "return": 5, "delete": 6}
BLOCK_FIELDS = ("body", "orelse", "finalbody")
PYTHON_NAMES = re.compile(r"(python[0-9.]*|py)(\.exe)?", re.IGNORECASE)
PYTEST_NAMES = re.compile(r"pytest(\.exe)?", re.IGNORECASE)
NON_PYTHON_CODE = (".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".rs", ".go", ".c", ".h", ".cpp", ".java")
SKIP_DIRS = {"__pycache__", "venv", "node_modules"}


@dataclass
class Mutant:
    file: str
    line: int
    stmt_line: int
    kind: str
    col: int
    operator: str
    original: str
    mutated: str
    source: str
    sha256: str

    def key(self, context=""):
        if context:
            return f"{self.sha256}:{self.line}:{self.operator}:{context}"
        return f"{self.sha256}:{self.line}:{self.operator}"


def mutant_paths(diff):
    lines = {}
    for path, line_no, _ in judge.added_lines(diff):
        if path.endswith(".py") and not is_test_file(path):
            lines.setdefault(path, set()).add(line_no)
    return lines


def non_python_suffixes(diff):
    suffixes = set()
    for path, _, _ in judge.added_lines(diff):
        parts = path.split("/")[:-1]
        if "tests" in parts or "test" in parts:
            continue
        suffix = Path(path).suffix.lower()
        if suffix in NON_PYTHON_CODE:
            suffixes.add(suffix)
    return sorted(suffixes)


def split_lines(text):
    return re.findall(r"[^\r\n]*(?:\r\n?|\n)|[^\r\n]+", text)


def walk(node, stmt_line, in_fstring):
    for child in ast.iter_child_nodes(node):
        line = child.lineno if isinstance(child, ast.stmt) else stmt_line
        fstring = in_fstring or isinstance(child, ast.JoinedStr)
        yield child, line, fstring
        yield from walk(child, line, fstring)


def segment(lines, lineno, start, end):
    return lines[lineno - 1].encode("utf-8")[start:end].decode("utf-8", errors="replace")


def swap_between(lines, left, right, old, new):
    if left.end_lineno != right.lineno:
        return None
    text = segment(lines, right.lineno, left.end_col_offset, right.col_offset)
    if text.strip(" \t()") != old:
        return None
    return right.lineno, left.end_col_offset, right.col_offset, text.replace(old, new, 1)


def edits(tree, lines):
    yield from deletions(tree, lines)
    for node, stmt_line, in_fstring in walk(tree, 1, False):
        if in_fstring:
            continue
        if isinstance(node, ast.Compare):
            for index, op in enumerate(node.ops):
                swap = COMPARE_SWAPS.get(type(op))
                left = node.left if index == 0 else node.comparators[index - 1]
                found = swap and swap_between(lines, left, node.comparators[index], *swap)
                if found:
                    yield stmt_line, "compare", f"{swap[0]} -> {swap[1]}", found
        elif isinstance(node, ast.BoolOp):
            swap = BOOL_SWAPS[type(node.op)]
            for left, right in zip(node.values, node.values[1:]):
                found = swap_between(lines, left, right, *swap)
                if found:
                    yield stmt_line, "boolop", f"{swap[0]} -> {swap[1]}", found
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            if node.lineno == node.operand.lineno:
                text = segment(lines, node.lineno, node.col_offset, node.operand.col_offset)
                if text.strip(" \t()") == "not":
                    yield stmt_line, "not", "not x -> x", (node.lineno, node.col_offset, node.operand.col_offset,
                                                           text.replace("not", "", 1))
        elif isinstance(node, ast.Constant) and node.lineno == node.end_lineno:
            text = segment(lines, node.lineno, node.col_offset, node.end_col_offset)
            place = (node.lineno, node.col_offset, node.end_col_offset)
            if node.value is True or node.value is False:
                if text == str(node.value):
                    flipped = str(not node.value)
                    yield stmt_line, "bool", f"{text} -> {flipped}", (*place, flipped)
            elif type(node.value) is int:
                yield stmt_line, "int", f"{text} -> {node.value + 1}", (*place, str(node.value + 1))
        elif isinstance(node, ast.Return) and node.value is not None:
            value = node.value
            if not (isinstance(value, ast.Constant) and value.value is None) and \
                    value.lineno == value.end_lineno == node.lineno:
                yield stmt_line, "return", "return -> return None", (node.lineno, value.col_offset,
                                                                      value.end_col_offset, "None")
        yield from deletions(node, lines)


def deletions(node, lines):
    blocks = [getattr(node, name) for name in BLOCK_FIELDS if isinstance(getattr(node, name, None), list)]
    for block in blocks:
        statements = [s for s in block if isinstance(s, ast.stmt)]
        if len(statements) < 2:
            continue
        for stmt in statements:
            if stmt.lineno != stmt.end_lineno or isinstance(stmt, (ast.Pass, ast.Import, ast.ImportFrom)):
                continue
            if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                    and isinstance(stmt.targets[0], ast.Name) and stmt.targets[0].id == "__all__"):
                continue
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                continue
            if getattr(stmt, "decorator_list", None):
                continue
            text = segment(lines, stmt.lineno, stmt.col_offset, stmt.end_col_offset)
            if lines[stmt.lineno - 1].strip() != text.strip():
                continue
            yield stmt.lineno, "delete", "delete statement", (stmt.lineno, stmt.col_offset, stmt.end_col_offset,
                                                              "pass")


def file_mutants(path, data, wanted):
    try:
        text = data.decode("utf-8-sig")
        tree = ast.parse(text, filename=path)
    except (UnicodeDecodeError, SyntaxError, ValueError):
        return []
    lines = split_lines(text)
    git_lines = list(accumulate((line.endswith("\n") for line in lines), initial=1))
    sha = hashlib.sha256(data).hexdigest()
    found = []
    for stmt_line, kind, operator, (lineno, start, end, new) in edits(tree, lines):
        if git_lines[lineno - 1] not in wanted:
            continue
        raw = lines[lineno - 1].encode("utf-8")
        changed = (raw[:start] + new.encode("utf-8") + raw[end:]).decode("utf-8")
        source = "".join(lines[:lineno - 1] + [changed] + lines[lineno:])
        found.append(Mutant(file=path, line=lineno, stmt_line=stmt_line, kind=kind, col=start, operator=operator,
                            original=lines[lineno - 1].rstrip("\r\n"), mutated=changed.rstrip("\r\n"),
                            source=source, sha256=sha))
    found.sort(key=lambda m: (m.line, RANK[m.kind], m.col, m.operator))
    seen = {}
    for mutant in found:
        count = seen[(mutant.line, mutant.operator)] = seen.get((mutant.line, mutant.operator), 0) + 1
        if count > 1:
            mutant.operator = f"{mutant.operator} #{count}"
    return found


def compiles(mutant):
    try:
        compile(mutant.source, mutant.file, "exec", dont_inherit=True)
    except (SyntaxError, ValueError):
        return False
    return True


def spread_pick(items, limit):
    if len(items) <= limit:
        return list(items)
    by_line = []
    seen = {}
    for mutant in items:
        if mutant.line not in seen:
            seen[mutant.line] = []
            by_line.append(seen[mutant.line])
        seen[mutant.line].append(mutant)
    ordered = []
    depth = 0
    while len(ordered) < limit:
        layer = [group[depth] for group in by_line if depth < len(group)]
        if not layer:
            break
        need = limit - len(ordered)
        if len(layer) <= need:
            ordered.extend(layer)
        else:
            step = (len(layer) - 1) / (need - 1) if need > 1 else 0
            for index in range(need):
                ordered.append(layer[round(index * step)])
        depth += 1
    ordered.sort(key=lambda m: (m.line, RANK[m.kind], m.col, m.operator))
    return ordered


def make_mutants(clone, lines, n):
    buckets = []
    for path in sorted(lines):
        full = Path(clone) / path
        if not full.is_file():
            continue
        valid = [m for m in file_mutants(path, full.read_bytes(), lines[path]) if compiles(m)]
        if valid:
            buckets.append(valid)
    if not buckets or n <= 0:
        return []
    quotas = [0] * len(buckets)
    remaining = n
    while remaining > 0:
        progressed = False
        for idx, bucket in enumerate(buckets):
            if quotas[idx] < len(bucket) and remaining > 0:
                quotas[idx] += 1
                remaining -= 1
                progressed = True
        if not progressed:
            break
    picked = [spread_pick(bucket, quota) for bucket, quota in zip(buckets, quotas)]
    chosen = []
    depth = 0
    while len(chosen) < n:
        added = False
        for group in picked:
            if depth < len(group):
                chosen.append(group[depth])
                added = True
                if len(chosen) >= n:
                    return chosen
        if not added:
            break
        depth += 1
    return chosen


def split_parts(command):
    try:
        tokens = judge.split_command(command)
    except ValueError:
        return []
    parts = [[]]
    for token in tokens:
        if token in ("&&", ";"):
            parts.append([])
        elif token.endswith(";"):
            parts[-1].append(token[:-1])
            parts.append([])
        else:
            parts[-1].append(token)
    return [part for part in parts if part]


def basename_of(token):
    return token.replace("\\", "/").rsplit("/", 1)[-1]


def test_command(commands):
    for command in reversed(commands):
        for words in reversed(split_parts(command)):
            if not words:
                continue
            base = basename_of(words[0])
            if len(words) >= 3 and PYTHON_NAMES.fullmatch(base) and words[1:3] == ["-m", "unittest"]:
                return "unittest", words[0], words[3:]
            if len(words) >= 3 and PYTHON_NAMES.fullmatch(base) and words[1:3] == ["-m", "pytest"]:
                return "pytest", words[0], words[3:]
            if PYTEST_NAMES.fullmatch(base):
                return "pytest", words[0], words[1:]
    return None


def unittest_command(commands):
    for command in reversed(commands):
        for words in reversed(split_parts(command)):
            if len(words) >= 3 and PYTHON_NAMES.fullmatch(basename_of(words[0])) and words[1:3] == ["-m", "unittest"]:
                return words[0], words[3:]
    return None


def unittest_args(commands):
    found = unittest_command(commands)
    return None if found is None else found[1]


def safe_is_file(path):
    try:
        return path.is_file()
    except OSError:
        return False


def sibling_python(candidate):
    parent = candidate.parent
    for name in ("python.exe", "python", "python3"):
        sibling = parent / name
        if safe_is_file(sibling):
            return str(sibling.resolve())
    return None


def resolve_python(exe, clone, env):
    is_pytest = PYTEST_NAMES.fullmatch(basename_of(exe)) is not None
    if "/" in exe or "\\" in exe:
        candidate = Path(exe.replace("\\", "/") if os.name != "nt" else exe)
        if not candidate.is_absolute():
            candidate = Path(clone) / candidate
        if is_pytest:
            found = sibling_python(candidate)
            if found:
                return found
            return sys.executable
        if safe_is_file(candidate):
            return str(candidate.resolve())
        if os.name == "nt" and not candidate.suffix:
            with_exe = candidate.with_suffix(".exe")
            if safe_is_file(with_exe):
                return str(with_exe.resolve())
    elif is_pytest and "PATH" in env:
        found = shutil.which(exe, path=env["PATH"])
        if found:
            sibling = sibling_python(Path(found))
            if sibling:
                return sibling
    elif "PATH" in env:
        found = shutil.which(exe, path=env["PATH"])
        if found:
            return found
    return sys.executable


def read_outcome(path):
    try:
        return read_json(path)
    except ValueError:
        return None


def run_harness(request, folder, name, cwd, env, timeout, log_path, python=None):
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"{name}.out.json"
    request = {**request, "out": str(out)}
    request_path = folder / f"{name}.json"
    request_path.write_text(json.dumps(request), encoding="utf-8")
    options = judge.group_options()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    timed_out = False
    with open(log_path, "wb") as log:
        proc = subprocess.Popen([python or sys.executable, str(HARNESS), str(request_path)], cwd=cwd, env=env,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **options)
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            judge.kill_tree(proc)
            proc.wait()
            code = None
            timed_out = True
    outcome = read_outcome(out) if out.is_file() and not timed_out else None
    return {"exit_code": code, "timed_out": timed_out, "seconds": round(time.monotonic() - start, 3),
            "outcome": outcome, "log": str(log_path)}


def cover_groups(ids, n):
    count = max(1, min(n, len(ids)))
    return [ids[index::count] for index in range(count)]


def merge_coverage(outcomes, ids):
    hits = {}
    for outcome in outcomes:
        for path, lines in outcome["hits"].items():
            for line, tests in lines.items():
                hits.setdefault(path, {}).setdefault(line, set()).update(tests)
    seconds = {test["id"]: test["seconds"] for outcome in outcomes for test in outcome["tests"]}
    return {"tracer": outcomes[0]["tracer"], "tests": [{"id": i, "seconds": seconds.get(i, 0.0)} for i in ids],
            "failed": list(dict.fromkeys(f for outcome in outcomes for f in outcome["failed"])),
            "hits": {path: {line: sorted(lines[line]) for line in sorted(lines, key=int)}
                     for path, lines in hits.items()}}


def startup_seconds(listed, runs):
    outside = [run["seconds"] - sum(test["seconds"] for test in run["outcome"]["tests"]) for run in runs]
    return listed["seconds"] + sum(max(0, seconds - listed["seconds"]) for seconds in outside)


def parallel_cover(argv, targets, tracer, folder, clone, run_env, limit, log_root, python=None, runner="unittest"):
    start = time.monotonic()
    logs = Path(log_root) / "mutants"
    listed = run_harness({"mode": "list", "argv": argv, "runner": runner}, folder, "list", clone, run_env, limit,
                         logs / "list.log", python=python)
    if listed["outcome"] is None:
        return {**listed, "seconds": round(time.monotonic() - start, 3), "groups": 0}
    ids = listed["outcome"]["tests"]
    if not ids:
        return {**listed, "outcome": {"tracer": tracer, "tests": [], "failed": [], "hits": {}}, "groups": 0,
                "startup": startup_seconds(listed, [])}
    groups = cover_groups(ids, os.cpu_count() or 1)
    left = limit - (time.monotonic() - start)

    def one(index):
        return run_harness({"mode": "cover", "argv": argv, "targets": targets, "tracer": tracer, "runner": runner,
                            "tests": groups[index]}, folder, f"cover-{index + 1}", clone, run_env, left,
                           logs / f"cover-{index + 1}.log", python=python)

    with ThreadPoolExecutor(max_workers=len(groups)) as pool:
        runs = list(pool.map(one, range(len(groups))))
    bad = next((r for r in runs if r["outcome"] is None), None)
    outcome = None if bad else merge_coverage([r["outcome"] for r in runs], ids)
    worst = bad or runs[0]
    return {"exit_code": worst["exit_code"], "timed_out": any(r["timed_out"] for r in runs), "outcome": outcome,
            "startup": None if bad else startup_seconds(listed, runs),
            "log": worst["log"], "seconds": round(time.monotonic() - start, 3), "groups": len(groups)}


def selected_tests(mutant, clone, coverage):
    hits = coverage["hits"].get(norm(Path(clone) / mutant.file), {})
    ids = set()
    for line in {mutant.line, mutant.stmt_line}:
        ids.update(hits.get(str(line), []))
    order = [test["id"] for test in sorted(coverage["tests"], key=lambda test: test["seconds"])]
    if IMPORT in ids:
        return order
    return [test_id for test_id in order if test_id in ids]


def norm(path):
    return os.path.normcase(os.path.abspath(path))


def time_limit(tests, coverage):
    seconds = {test["id"]: test["seconds"] for test in coverage["tests"]}
    return 2 * sum(seconds[t] for t in tests) + 1


def test_limits(tests, coverage):
    seconds = {test["id"]: test["seconds"] for test in coverage["tests"]}
    return {t: 2 * seconds[t] + 1 for t in tests}


def is_test_file(rel):
    if not rel.endswith(".py"):
        return False
    parts = rel.split("/")
    if "tests" in parts[:-1] or "test" in parts[:-1]:
        return True
    name = parts[-1]
    return name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"


def skip_dir(name, beside):
    return name in SKIP_DIRS


def files_sha(seed, clone, skip, wanted):
    h = hashlib.sha256(seed.encode("utf-8"))
    root = Path(clone)
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and not skip(d, filenames)]
        for name in filenames:
            path = Path(dirpath) / name
            rel = path.relative_to(root).as_posix()
            if wanted(rel) and path.is_file():
                found.append((rel, path))
    for rel, path in sorted(found):
        h.update(f"{rel}\0".encode("utf-8") + path.read_bytes() + b"\0")
    return h.hexdigest()


def test_context(clone, runner, argv):
    return files_sha(f"{runner}\0{json.dumps(list(argv))}\0", clone, skip_dir, is_test_file)


def source_context(clone, runner, argv):
    return files_sha(test_context(clone, runner, argv), clone, skip_dir, lambda rel: rel.endswith(".py"))


def load_cache(cache_path):
    if cache_path is None or not Path(cache_path).is_file():
        return {}
    try:
        data = read_json(cache_path)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def describe(mutant, context=""):
    return {"file": mutant.file, "line": mutant.line, "operator": mutant.operator, "original": mutant.original,
            "mutated": mutant.mutated, "key": mutant.key(context)}


def mutation_check(clone, diff, gate, env, work, log_root, cache_path, tracer="auto"):
    start = time.monotonic()
    record = {"passed": True, "n": gate.mutants, "made": 0, "killed": 0, "survived": 0, "uncovered": 0,
              "not_run": 0, "cached": 0, "budget": gate.mutants_budget, "seconds": 0.0,
              "workers": os.cpu_count() or 1, "mutants": []}
    lines = mutant_paths(diff)
    mutants = make_mutants(clone, lines, gate.mutants)
    record["made"] = len(mutants)

    def finish(skipped=None):
        if skipped:
            record["skipped"] = skipped
        record["seconds"] = round(time.monotonic() - start, 3)
        return record, items

    items = []
    if not mutants:
        if not lines:
            other = non_python_suffixes(diff)
            if other:
                record["unsupported_languages"] = other
                return finish(f"no Python source lines added; mutation testing skipped for {', '.join(other)}")
        return finish()
    found = test_command(gate.commands)
    if found is None:
        return finish("the gate has no python -m unittest or pytest command")
    runner, exe, argv = found
    python_exe = resolve_python(exe, clone, env)
    run_env = {**os.environ, **env, "PYTHONDONTWRITEBYTECODE": "1"}
    folder = Path(work) / "mutants"
    targets = sorted({norm(Path(clone) / path) for path in lines if (Path(clone) / path).is_file()})
    cover = parallel_cover(argv, targets, tracer, folder, clone, run_env, gate.timeout, log_root, python=python_exe,
                           runner=runner)
    coverage = cover["outcome"]
    if coverage is None:
        return finish(f"the coverage run failed (exit code {cover['exit_code']}, timed out "
                      f"{cover['timed_out']}); see {cover['log']}")
    record["coverage"] = {"tracer": coverage["tracer"], "tests": len(coverage["tests"]),
                          "seconds": cover["seconds"], "groups": cover["groups"]}
    if coverage["failed"]:
        record["coverage"]["failed"] = coverage["failed"]
        return finish("baseline failing")
    reached = {path: found for path, found in lines.items() if coverage["hits"].get(norm(Path(clone) / path))}
    record["skipped_files"] = sorted(set(lines) - set(reached))
    mutants = make_mutants(clone, reached, gate.mutants)
    record["made"] = len(mutants)
    deadline = time.monotonic() + gate.mutants_budget

    timed_out = {"verdict": "killed", "reason": "timeout"}
    cache = {key: hit for key, hit in load_cache(cache_path).items() if hit != timed_out}
    context = source_context(clone, runner, argv)
    results = [None] * len(mutants)
    jobs = []
    for index, mutant in enumerate(mutants):
        hit = cache.get(mutant.key(context))
        if hit is not None:
            results[index] = {**describe(mutant, context), **hit, "cached": True}
            continue
        tests = selected_tests(mutant, clone, coverage)
        if not tests:
            results[index] = {**describe(mutant, context), "verdict": "uncovered", "tests": 0, "cached": False}
            continue
        jobs.append((index, mutant, tests))

    def run_one(job, again=""):
        index, mutant, tests = job
        room = deadline - time.monotonic()
        if room <= 0:
            return index, {**describe(mutant, context), "verdict": "not_run", "reason": "budget", "cached": False}
        source = folder / f"mutant-{index + 1}.py"
        source.write_text(mutant.source, encoding="utf-8", newline="")
        limit = time_limit(tests, coverage)
        stop = limit + 2 * cover["startup"] + 5
        ran = run_harness({"mode": "run", "argv": argv, "tests": tests, "target": norm(Path(clone) / mutant.file),
                           "source": str(source), "limits": test_limits(tests, coverage), "runner": runner}, folder,
                          f"mutant-{index + 1}{again}", clone, run_env, min(stop, room),
                          Path(log_root) / "mutants" / f"{index + 1}{again}.log", python=python_exe)
        entry = {**describe(mutant, context), "tests": len(tests), "limit": round(limit, 3), "seconds": ran["seconds"],
                 "cached": False}
        if ran["timed_out"] and room < stop:
            entry.update(verdict="not_run", reason="budget")
        elif ran["timed_out"]:
            entry.update(verdict="killed", reason="timeout")
        elif ran["outcome"] is not None and ran["outcome"].get("timeout"):
            entry.update(verdict="killed", reason="timeout", test=ran["outcome"]["timeout"])
        elif ran["exit_code"] == 0:
            entry.update(verdict="survived")
        elif ran["outcome"] is None:
            entry.update(verdict="killed", reason="crashed")
        else:
            entry.update(verdict="killed", reason="failed")
        return index, entry

    if jobs:
        with ThreadPoolExecutor(max_workers=record["workers"]) as pool:
            for index, entry in pool.map(run_one, jobs):
                results[index] = entry
    for job in jobs:
        if results[job[0]].get("reason") == "timeout":
            index, entry = run_one(job, "-again")
            if entry["verdict"] == "not_run":
                entry["reason"] = "timeout"
            results[index] = {**entry, "rerun": True}

    for entry in results:
        record[entry["verdict"]] += 1
        record["cached"] += entry["cached"]
        if not entry["cached"] and entry.get("reason") not in ("budget", "timeout") and cache_path is not None:
            cache[entry["key"]] = {key: entry[key] for key in ("verdict", "reason") if key in entry}
        if entry["verdict"] in ("survived", "uncovered"):
            items.append({"kind": "mutant", "file": entry["file"], "line": entry["line"],
                          "operator": entry["operator"], "text": entry["mutated"], "original": entry["original"],
                          "verdict": entry["verdict"]})
    record["mutants"] = results
    if cache_path is not None:
        write_json(cache_path, cache)
    return finish()
