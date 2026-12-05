"""The strict judge: apply the patches to a fresh clone, check scope, run the gate, scan for shortcuts."""

import os
import re
import signal
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

from .store import LightjobError, sha256_file

DEFAULT_TIMEOUT = 1800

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
WORDING = re.compile(r"\b(skip\w*|disabl\w*|bypass\w*)", re.IGNORECASE)
JUDGE_IDENTITY = ["-c", "user.name=lightjob judge", "-c", "user.email=judge@lightjob.invalid"]


def git(args, cwd, check=True):
    """Run git without a terminal or stdin; return the completed process with text output."""
    proc = subprocess.run(
        ["git", "-c", "core.quotePath=false", *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and proc.returncode != 0:
        raise LightjobError(f"git {' '.join(args)} failed in {cwd}: {proc.stderr.strip()}")
    return proc


def fenced_block(text, name):
    """Return the lines of the fenced block ```name in text, or None when it is absent."""
    text = text.replace("\r\n", "\n")
    match = re.search(r"^```" + re.escape(name) + r"[ \t]*\n(.*?)^```[ \t]*$", text, re.M | re.S)
    if match is None:
        return None
    return [line.strip() for line in match.group(1).split("\n") if line.strip()]


def parse_spec(text):
    """Return (scope globs, gate commands, timeout seconds) from the spec text."""
    scope = fenced_block(text, "lightjob-scope")
    gate = fenced_block(text, "lightjob-gate")
    if not scope:
        raise LightjobError("the spec has no non-empty ```lightjob-scope block; add one with one glob per line")
    if gate is None:
        raise LightjobError("the spec has no ```lightjob-gate block; add one with one command per line")
    timeout = DEFAULT_TIMEOUT
    commands = []
    for line in gate:
        found = re.fullmatch(r"timeout:\s*(\S+)", line)
        if found is None:
            commands.append(line)
            continue
        try:
            timeout = float(found.group(1))
        except ValueError:
            timeout = 0
        if not timeout > 0:
            raise LightjobError(f"the gate line {line!r} must give a positive number of seconds")
    if not commands:
        raise LightjobError("the ```lightjob-gate block holds no command; add at least one")
    return scope, commands, timeout


def glob_regex(pattern):
    """Translate a path glob: ** matches across '/', * and ? stay within one path segment."""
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


def added_lines(diff):
    """Yield (path, line number, text) for every added line of a unified diff with b/ prefixes."""
    path = None
    line_no = 0
    for line in diff.split("\n"):
        if line.startswith("+++ "):
            target = line[4:].rstrip("\t")
            path = target[2:] if target.startswith("b/") else None
        elif line.startswith("@@"):
            found = re.match(r"@@ -\S+ \+(\d+)", line)
            line_no = int(found.group(1)) if found else 0
        elif line.startswith("+") and path is not None:
            yield path, line_no, line[1:]
            line_no += 1
        elif line.startswith(" "):
            line_no += 1


def is_test_path(path):
    return any("test" in part.lower() for part in path.split("/"))


def shortcut_hits(diff):
    """Return one hit per added line that holds a shortcut marker or skip wording near test code."""
    hits = []
    for path, line_no, text in added_lines(diff):
        markers = [m for m in SHORTCUT_MARKERS if m in text]
        near_test = is_test_path(path) or "test" in text.lower()
        if near_test:
            markers += [w for w in dict.fromkeys(m.group(0) for m in WORDING.finditer(text))]
        if markers:
            hits.append({"file": path, "line": line_no, "text": text.strip(), "markers": markers})
    return hits


def deviation_lines(notes):
    """Every non-empty line under a heading named Deviations, up to the next heading."""
    lines = []
    inside = False
    for line in notes.replace("\r\n", "\n").split("\n"):
        heading = re.match(r"\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$", line)
        if heading:
            inside = heading.group(1).strip().lower() == "deviations"
        elif inside and line.strip():
            lines.append(line.strip())
    return lines


def kill_tree(proc):
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
        )
    else:
        os.killpg(proc.pid, signal.SIGKILL)


def run_gate_command(command, cwd, timeout, log_path):
    """Run one gate command through the shell; its whole output goes to log_path."""
    options = {}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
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


def unpack_delivery(tar_path, dest):
    """Write the delivery's patches out of its tar; return (patch paths in order, notes text)."""
    patches = []
    notes = ""
    with tarfile.open(tar_path) as tar:
        members = sorted((m for m in tar.getmembers() if m.isfile()), key=lambda m: m.name)
        for member in members:
            name = member.name.replace("\\", "/")
            data = tar.extractfile(member).read()
            if name == "notes.md":
                notes = data.decode("utf-8", errors="replace")
            elif name.startswith("patches/") and name.endswith(".patch"):
                target = dest / f"{len(patches):04d}.patch"
                target.write_bytes(data)
                patches.append(target)
    return patches, notes


def judge_delivery(job, delivery, spec_text, work_root, log_root):
    """Judge one delivery in a fresh clone and return the report (without open item ids)."""
    work_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f"{delivery['n']}-", dir=work_root))
    patch_dir = work / "patches"
    patch_dir.mkdir()
    patches, notes = unpack_delivery(delivery["tar"], patch_dir)
    clone = work / "clone"
    git(["clone", "--quiet", "--shared", "--no-checkout", job["repo"], str(clone)], cwd=work)
    git(["checkout", "--quiet", "--detach", job["commit"]], cwd=clone)

    checks = {}
    if not patches:
        applied = False
        detail = "the delivery holds no patches/*.patch file"
    else:
        am = git([*JUDGE_IDENTITY, "am", "--quiet", *[str(p) for p in patches]], cwd=clone, check=False)
        applied = am.returncode == 0
        detail = f"{len(patches)} patch(es) applied with git am" if applied else (am.stdout + am.stderr).strip()
        if not applied:
            git(["am", "--abort"], cwd=clone, check=False)
    checks["apply"] = {"passed": applied, "detail": detail, "clone": str(clone)}

    scope, commands, timeout = parse_spec(spec_text)
    hits = []
    if applied:
        names = git(["diff", "--name-only", "--no-renames", "-z", job["commit"], "HEAD"], cwd=clone).stdout
        paths = [p for p in names.split("\0") if p]
        outside = outside_scope(paths, scope)
        checks["scope"] = {"passed": not outside, "globs": scope, "paths": paths, "outside": outside}
        results = [
            run_gate_command(cmd, clone, timeout, log_root / f"gate-{i + 1}.log")
            for i, cmd in enumerate(commands)
        ]
        passed = all(r["exit_code"] == 0 for r in results)
        checks["gate"] = {"passed": passed, "timeout": timeout, "commands": results}
        diff = git(
            ["diff", "-U0", "--no-color", "--no-ext-diff", "--no-renames",
             "--src-prefix=a/", "--dst-prefix=b/", job["commit"], "HEAD"],
            cwd=clone,
        ).stdout
        hits = shortcut_hits(diff)
    else:
        not_run = "not run: the patches did not apply"
        checks["scope"] = {"passed": False, "detail": not_run, "globs": scope}
        checks["gate"] = {"passed": False, "detail": not_run, "timeout": timeout, "commands": []}

    items = [{"kind": "shortcut", **hit} for hit in hits]
    items += [{"kind": "deviation", "file": "notes.md", "text": line} for line in deviation_lines(notes)]
    for index, item in enumerate(items, start=1):
        item["id"] = f"item-{index}"
    return {"checks": checks, "open_items": items, "work": str(work)}
