"""The strict judge: apply the patches to a fresh or warm clone, check scope, run the gate, scan for shortcuts."""

import os
import re
import signal
import subprocess
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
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


@dataclass
class GateSpec:
    """What the spec says about judging: scope, gate commands and the options of the gate block."""

    scope: list
    commands: list
    timeout: float = DEFAULT_TIMEOUT
    warm: bool = False
    keep: list = field(default_factory=list)
    siblings: list = field(default_factory=list)


SIBLING = re.compile(r"(?P<name>[A-Za-z0-9._-]+)=(?P<path>.+)@(?P<commit>[^@\s]+)")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def parse_spec(text):
    """Return the GateSpec of the spec text: its scope globs, gate commands and gate options."""
    scope = fenced_block(text, "lightjob-scope")
    gate = fenced_block(text, "lightjob-gate")
    if not scope:
        raise LightjobError("the spec has no non-empty ```lightjob-scope block; add one with one glob per line")
    if gate is None:
        raise LightjobError("the spec has no ```lightjob-gate block; add one with one command per line")
    spec = GateSpec(scope=scope, commands=[])
    for line in gate:
        option = re.fullmatch(r"(timeout|warm|keep|sibling):\s*(.*)", line)
        if option is None:
            spec.commands.append(line)
            continue
        key, value = option.group(1), option.group(2).strip()
        if key == "timeout":
            try:
                spec.timeout = float(value)
            except ValueError:
                spec.timeout = 0
            if not spec.timeout > 0:
                raise LightjobError(f"the gate line {line!r} must give a positive number of seconds")
        elif key == "warm":
            if value.lower() not in ("true", "false"):
                raise LightjobError(f"the gate line {line!r} must read warm: true or warm: false")
            spec.warm = value.lower() == "true"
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
    names = [s["name"] for s in spec.siblings]
    if len(set(names)) != len(names):
        raise LightjobError(f"the gate block names a sibling twice: {', '.join(names)}")
    return spec


def parse_env(text):
    """Return the variables of the optional ```lightjob-env block, one NAME=value per line."""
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


NO_DEVIATION = ("none", "nodeviations")


def deviation_lines(notes):
    """Every non-empty line under a heading named Deviations, up to the next heading.

    A line that reads none or no deviations, ignoring case, punctuation and spaces, is left out.
    """
    lines = []
    inside = False
    for line in notes.replace("\r\n", "\n").split("\n"):
        heading = re.match(r"\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$", line)
        if heading:
            inside = heading.group(1).strip().lower() == "deviations"
        elif inside and line.strip():
            if re.sub(r"[\W_]+", "", line.lower()) not in NO_DEVIATION:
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


def run_gate_command(command, cwd, timeout, log_path, env=None):
    """Run one gate command through the shell, with env added to its environment; output goes to log_path."""
    options = {"env": {**os.environ, **(env or {})}}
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


def git_step(args, cwd):
    """Run one git command for the clone's reset and return its command line and exit code."""
    proc = git(args, cwd=cwd, check=False)
    step = {"command": "git " + " ".join(args), "exit_code": proc.returncode}
    if proc.returncode != 0:
        step["output"] = (proc.stdout + proc.stderr).strip()
    return step


def is_clone(path):
    """True when path is the top of a git working tree."""
    if not (path / ".git").exists():
        return False
    top = git(["rev-parse", "--show-toplevel"], cwd=path, check=False)
    return top.returncode == 0 and Path(top.stdout.strip()).resolve() == path.resolve()


def fresh_clone(repo, commit, clone):
    git(["clone", "--quiet", "--shared", "--no-checkout", repo, str(clone)], cwd=clone.parent)
    git(["checkout", "--quiet", "--detach", commit], cwd=clone)


def reset_warm_clone(clone, commit, keep):
    """Bring a reused clone back to the pinned commit; only paths matching keep survive the clean."""
    steps = [git_step(["am", "--abort"], clone)]
    steps.append(git_step(["checkout", "--quiet", "--force", "--detach", commit], clone))
    clean = ["clean", "-fdx", "--quiet"]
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
    """Return (clone path, clone record): a reused warm clone, a new warm clone or a fresh one."""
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
    """Clone each sibling repository next to the clone at its commit; a warm clone keeps its siblings."""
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


def judge_delivery(job, delivery, spec_text, work_root, log_root, warm_root):
    """Judge one delivery in a fresh or warm clone and return the report (without open item ids)."""
    gate = parse_spec(spec_text)
    env = parse_env(spec_text)
    work_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f"{delivery['n']}-", dir=work_root))
    patch_dir = work / "patches"
    patch_dir.mkdir()
    patches, notes = unpack_delivery(delivery["tar"], patch_dir)
    clone, clone_record = prepare_clone(job, gate, work, warm_root)
    siblings = prepare_siblings(job, gate, clone, clone_record["reused"])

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

    scope, commands, timeout = gate.scope, gate.commands, gate.timeout
    hits = []
    if applied:
        names = git(["diff", "--name-only", "--no-renames", "-z", job["commit"], "HEAD"], cwd=clone).stdout
        paths = [p for p in names.split("\0") if p]
        outside = outside_scope(paths, scope)
        checks["scope"] = {"passed": not outside, "globs": scope, "paths": paths, "outside": outside}
        results = [
            run_gate_command(cmd, clone, timeout, log_root / f"gate-{i + 1}.log", env)
            for i, cmd in enumerate(commands)
        ]
        passed = all(r["exit_code"] == 0 for r in results)
        checks["gate"] = {"passed": passed, "timeout": timeout, "env": sorted(env), "commands": results}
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
    return {"checks": checks, "open_items": items, "work": str(work), "clone": clone_record,
            "siblings": siblings}
