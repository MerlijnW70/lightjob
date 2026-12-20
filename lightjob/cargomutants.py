import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from . import judge
from .store import read_json, write_json

MIN_BUDGET = 1
MAX_BUDGET = 3600
DEFAULT_BUDGET = 600
VERSION_TIMEOUT = 60
INSTALL = "cargo install cargo-mutants"
KILLED = ("CaughtMutant", "Timeout")


def rust_changed(diff):
    for line in diff.splitlines():
        if line.startswith(("--- a/", "+++ b/")) and line.rstrip().endswith(".rs"):
            return True
    return False


def diff_sections(diff):
    sections = []
    current = []
    path = None
    for line in diff.splitlines(keepends=True):
        if line.startswith("diff --git "):
            if current:
                sections.append((path, "".join(current)))
            current = [line]
            path = None
            continue
        current.append(line)
        if line.startswith("+++ b/"):
            path = line[6:].strip()
        elif path is None and line.startswith("--- a/"):
            path = line[6:].strip()
    if current:
        sections.append((path, "".join(current)))
    return sections


def context_sha(clone, version, extra):
    h = hashlib.sha256()
    h.update(f"v:{version}\n".encode("utf-8"))
    h.update(f"a:{' '.join(extra)}\n".encode("utf-8"))
    root = Path(clone)
    for name in ("Cargo.toml", "Cargo.lock"):
        p = root / name
        if p.is_file():
            h.update(f"f:{name}\n".encode("utf-8"))
            h.update(p.read_bytes())
    tests_dir = root / "tests"
    if tests_dir.is_dir():
        for p in sorted(tests_dir.rglob("*.rs")):
            if p.is_file():
                rel = p.relative_to(root).as_posix()
                h.update(f"t:{rel}\n".encode("utf-8"))
                h.update(p.read_bytes())
    return h.hexdigest()


def file_key(clone, rel, ctx):
    target = Path(clone) / rel
    digest = hashlib.sha256(target.read_bytes()).hexdigest() if target.is_file() else "deleted"
    return f"cargo:{rel}:{digest}:{ctx}"


def cargo_args(diff_file, output, extra):
    args = ["mutants", "--in-diff", str(diff_file), "--no-shuffle", "--output", str(output)]
    if extra:
        args += ["--", *extra]
    return args


def find_cargo(env):
    return shutil.which("cargo", path=env.get("PATH"))


def cargo_version(cargo, clone, env):
    try:
        proc = subprocess.run([cargo, "mutants", "--version"], cwd=clone, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, errors="replace", timeout=VERSION_TIMEOUT,
                              **judge.no_window())
    except subprocess.TimeoutExpired:
        return None
    words = proc.stdout.split()
    if proc.returncode != 0 or len(words) < 2 or words[0] != "cargo-mutants":
        return None
    return words[1]


def run_cargo(argv, clone, env, budget, log_path):
    options = judge.group_options()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    stopped = False
    with open(log_path, "wb") as log:
        proc = subprocess.Popen(argv, cwd=clone, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                stderr=subprocess.STDOUT, **options)
        try:
            code = proc.wait(timeout=budget)
        except subprocess.TimeoutExpired:
            judge.kill_tree(proc)
            proc.wait()
            code = None
            stopped = True
    if stopped:
        with open(log_path, "ab") as log:
            log.write(f"\n[lightjob] stopped after the mutation budget of {budget} s\n".encode("utf-8"))
    return code, stopped


def no_mutants(log_path):
    try:
        text = Path(log_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return any(line.strip() == "INFO No mutants to filter" for line in text.splitlines())


def read_outcomes(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("outcomes"), list):
        return None
    found = []
    for outcome in data["outcomes"]:
        scenario = outcome.get("scenario") if isinstance(outcome, dict) else None
        if isinstance(scenario, dict) and isinstance(scenario.get("Mutant"), dict):
            found.append((scenario["Mutant"], outcome.get("summary")))
    return found


def mutant_entry(mutant, summary):
    span = mutant.get("span") or {}
    line = (span.get("start") or {}).get("line")
    entry = {"file": mutant.get("file"), "line": line, "text": mutant.get("name"), "summary": summary}
    if summary == "MissedMutant":
        entry["verdict"] = "survived"
    elif summary in KILLED:
        entry["verdict"] = "killed"
    elif summary == "Unviable":
        entry["verdict"] = "unviable"
    else:
        entry["verdict"] = "other"
    return entry


def load_cache(cache_path):
    if cache_path is None or not Path(cache_path).is_file():
        return {}
    try:
        data = read_json(cache_path)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def cargo_check(clone, diff, gate, env, work, log_root, cache_path=None):
    start = time.monotonic()
    record = {"passed": True, "n": "cargo", "made": 0, "killed": 0, "survived": 0, "unviable": 0, "other": 0,
              "cached": 0, "budget": gate.mutants_budget, "seconds": 0.0, "version": None, "stopped": False,
              "mutants": []}
    items = []

    def finish(failure=None):
        if failure:
            record["passed"] = False
            record["detail"] = failure
        record["seconds"] = round(time.monotonic() - start, 3)
        return record, items

    if not rust_changed(diff):
        return finish()
    run_env = {**os.environ, **env}
    cargo = find_cargo(run_env)
    version = cargo_version(cargo, clone, run_env) if cargo else None
    if version is None:
        return finish(f"cargo-mutants is not installed; install it with `{INSTALL}`")
    record["version"] = version

    cache = load_cache(cache_path)
    ctx = context_sha(clone, version, gate.mutants_args) if cache_path is not None else None
    sections = diff_sections(diff)
    cached_entries = []
    uncached_sections = []
    uncached_rust = {}
    if cache_path is not None and sections and all(p is not None for p, _ in sections):
        for rel, chunk in sections:
            if rel.endswith(".rs") and not rel.startswith("tests/"):
                key = file_key(clone, rel, ctx)
                hit = cache.get(key)
                if isinstance(hit, list):
                    for entry in hit:
                        cached_entries.append({**entry, "cached": True})
                    continue
                uncached_rust[rel] = key
            uncached_sections.append(chunk)
        run_diff = "".join(uncached_sections)
    else:
        run_diff = diff

    new_entries = []
    if rust_changed(run_diff):
        folder = Path(work) / "cargo-mutants"
        folder.mkdir(parents=True, exist_ok=True)
        diff_file = folder / "delivery.diff"
        diff_file.write_text(run_diff, encoding="utf-8", newline="")
        output = folder / "out"
        argv = [cargo, *cargo_args(diff_file, output, gate.mutants_args)]
        log_path = Path(log_root) / "mutants" / "cargo-mutants.log"
        record["log"] = str(log_path)
        code, stopped = run_cargo(argv, clone, run_env, gate.mutants_budget, log_path)
        record["exit_code"] = code
        record["stopped"] = stopped
        found = read_outcomes(output / "mutants.out" / "outcomes.json")
        if found is None and code == 0 and no_mutants(log_path):
            found = []
        if not stopped and code != 0 and not found:
            return finish(f"cargo-mutants exited with code {code} before testing any mutant; see {log_path}")
        if found is None:
            return finish(f"cargo-mutants wrote no readable outcomes.json; see {log_path}")
        by_file = {rel: [] for rel in uncached_rust}
        for mutant, summary in found:
            entry = mutant_entry(mutant, summary)
            new_entries.append(entry)
            norm_file = (entry.get("file") or "").replace("\\", "/")
            if norm_file in by_file:
                by_file[norm_file].append(entry)
        if cache_path is not None and not stopped and uncached_rust:
            for rel, key in uncached_rust.items():
                cache[key] = by_file[rel]
            write_json(cache_path, cache)
    else:
        record["exit_code"] = 0

    all_entries = cached_entries + new_entries
    for entry in all_entries:
        record["mutants"].append(entry)
        record[entry["verdict"]] += 1
        if entry.get("cached"):
            record["cached"] += 1
        if entry["verdict"] == "survived":
            items.append({"kind": "mutant", "file": entry["file"], "line": entry["line"], "text": entry["text"],
                          "verdict": "survived"})
    record["made"] = len(all_entries)
    return finish()
