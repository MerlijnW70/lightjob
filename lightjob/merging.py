import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

from . import judge
from .store import LightjobError

IN_PROGRESS = ("rebase-apply", "rebase-merge", "MERGE_HEAD", "CHERRY_PICK_HEAD")
OWN_IDENTITY = ["-c", "user.useConfigOnly=true"]


def run_git(args, cwd):
    return subprocess.run(["git", "--no-optional-locks", "-c", "core.quotePath=false", *args], cwd=cwd,
                          stdin=subprocess.DEVNULL, capture_output=True, **judge.no_window())


def output(proc):
    return (proc.stdout + proc.stderr).decode("utf-8", errors="replace").strip()


def checked(args, cwd):
    proc = judge.retried(lambda: run_git(args, cwd), lambda: None)
    if proc.returncode != 0:
        raise LightjobError(f"git {' '.join(args)} failed in {cwd}: {output(proc)}")
    return proc.stdout.decode("utf-8", errors="replace")


def read(args, cwd):
    return checked(args, cwd).strip()


def look(repo):
    args = ["rev-parse", "HEAD"]
    for name in IN_PROGRESS:
        args += ["--git-path", name]
    head, *paths = read(args, repo).splitlines()
    status = checked(["status", "--porcelain", "-z", "--untracked-files=all"], repo)
    entries = [entry for entry in status.split("\0") if entry]
    for name, path in zip(IN_PROGRESS, paths):
        if (Path(repo) / path).exists():
            return head, f"a git operation is in progress in {repo}: {name} exists; finish or abort it first", []
    if any(entry[0] not in " ?" for entry in entries):
        return head, f"the index of {repo} differs from HEAD; commit or unstage those changes first", []
    return head, None, [entry[3:] for entry in entries]


def ignores_case(repo):
    return run_git(["config", "--bool", "core.ignorecase"], repo).stdout.strip() == b"true"


def split_dirty(dirty, touched, ignores):
    key = str.casefold if dirty and ignores() else str
    names = {key(path) for path in touched}
    return [p for p in dirty if key(p) in names], [p for p in dirty if key(p) not in names]


def conflict(repo, hit):
    return f"local changes in {repo} touch paths the patches change: {', '.join(hit)}; commit or stash them first"


def long_path(path):
    raw = str(path)
    if os.name != "nt" or raw.startswith("\\\\?\\"):
        return raw
    resolved = os.path.realpath(raw)
    if resolved.startswith("\\\\"):
        return "\\\\?\\UNC\\" + resolved[2:]
    return "\\\\?\\" + resolved


def tree_bytes(path):
    total = 0
    stack = [long_path(path)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _retry_remove(func, target, exc):
    if not isinstance(exc, PermissionError):
        raise exc
    if os.name != "nt":
        parent = os.path.dirname(target)
        if os.path.exists(parent):
            os.chmod(parent, stat.S_IRWXU)
    os.chmod(target, stat.S_IRWXU if os.path.isdir(target) else stat.S_IWUSR)
    func(target)


def remove_tree(path):
    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(long_path(path), onexc=_retry_remove)
        else:
            shutil.rmtree(long_path(path), onerror=lambda func, target, info: _retry_remove(func, target, info[1]))
    except OSError as exc:
        return f"cannot remove {path}: {exc}"
    return None


def apply_patches(cwd, identity, patches, undo):
    names = [str(p) for p in patches]
    plain = [*identity, "am", "--keep-cr", "--quiet", *names]
    am = judge.retried(lambda: run_git(plain, cwd), lambda: undo(plain))
    if am.returncode == 0 or judge.denied(am.stderr):
        return am
    run_git([*identity, "am", "--abort"], cwd)
    return run_git([*identity, "am", "-3", "--keep-cr", "--quiet", *names], cwd)


def restore(repo, head, touched):
    run_git(["am", "--abort"], repo)
    if not touched:
        return
    listed = read(["ls-tree", "-r", "-z", "--name-only", head, "--", *touched], repo).split("\0")
    tracked = [path for path in listed if path]
    if tracked:
        run_git(["checkout", head, "--", *tracked], repo)
    for path in sorted(set(touched) - set(tracked)):
        (Path(repo) / path).unlink(missing_ok=True)


def merge_delivery(job, delivery, spec_text, attempt):
    gate = judge.parse_spec(spec_text)
    env = judge.parse_env(spec_text)
    commands = judge.parse_merge(spec_text) or gate.commands
    repo = Path(job["repo"])
    head, refusal, dirty = look(repo)
    if refusal:
        raise LightjobError(f"job_merge refused: {refusal}")
    work = Path(attempt) / "work"
    record = {"merged": False, "head": head, "base": head, "commands": [], "untested_local_changes": dirty,
              "failed": None}
    try:
        tested(job, gate, env, commands, delivery, dirty, Path(attempt), record)
    finally:
        removal = remove_tree(work)
        if removal:
            record["cleanup"] = removal
    return record


def tested(job, gate, env, commands, delivery, dirty, attempt, record):
    repo, head = Path(job["repo"]), record["base"]
    patch_dir = attempt / "work" / "patches"
    patch_dir.mkdir(parents=True)
    patches, _ = judge.unpack_delivery(delivery["tar"], patch_dir)
    clone = attempt / "work" / "clone"
    judge.fresh_clone(str(repo), head, clone)
    judge.prepare_siblings(job, gate, clone, False)
    am = apply_patches(clone, judge.JUDGE_IDENTITY, patches, lambda args: judge.undo_failed(args, clone))
    if am.returncode != 0:
        record["failed"] = f"the patches do not apply on HEAD {head}: {output(am)}"
        return
    log = read(["log", "--no-renames", "--name-only", "-z", "--format=%x01%T", f"{head}..HEAD"], clone)
    tokens = [token.lstrip("\n") for token in log.split("\0")]
    tree = next((token[1:] for token in tokens if token.startswith("\x01")), None)
    touched = sorted({token for token in tokens if token and not token.startswith("\x01")})
    hit, record["untested_local_changes"] = split_dirty(dirty, touched, lambda: ignores_case(repo))
    if hit:
        raise LightjobError(f"job_merge refused: {conflict(repo, hit)}")
    for number, command in enumerate(commands, start=1):
        result = judge.run_gate_command(command, clone, gate.timeout, attempt / "logs" / f"merge-{number}.log", env)
        record["commands"].append(result)
        if result["timed_out"]:
            record["failed"] = f"merge command {number} timed out after {gate.timeout} s: {command}"
            return
        if result["exit_code"] != 0:
            record["failed"] = f"merge command {number} exited {result['exit_code']}: {command}"
            return
    record["failed"] = apply_to_repo(repo, tree, touched, patches, record)


def apply_to_repo(repo, tree, touched, patches, record):
    head = record["base"]
    moved, refusal, dirty = look(repo)
    record["head"] = moved
    if moved != head:
        return f"HEAD of {repo} moved from {head} to {moved} while the merge commands ran"
    if refusal:
        return refusal
    if tree is None:
        record["merged"] = True
        record["already_applied"] = True
        return None
    hit = split_dirty(dirty, touched, lambda: ignores_case(repo))[0]
    if hit:
        return conflict(repo, hit)
    identity = run_git([*OWN_IDENTITY, "var", "GIT_COMMITTER_IDENT"], repo)
    if identity.returncode != 0:
        return f"no git identity in {repo}: {output(identity)}; set user.name and user.email"
    am = apply_patches(repo, OWN_IDENTITY, patches, lambda args: restore(repo, head, touched))
    if am.returncode != 0:
        restore(repo, head, touched)
        return f"git am in {repo} failed: {output(am)}; the repository was restored"
    new_head, applied = read(["rev-parse", "HEAD", "HEAD^{tree}"], repo).splitlines()
    if applied != tree:
        reset = run_git(["reset", "--quiet", "--keep", head], repo)
        if reset.returncode != 0:
            return (f"the tree of {repo} HEAD {applied} differs from the tested tree {tree}; "
                    f"git reset --keep {head} failed: {output(reset)}")
        return f"the tree of {repo} HEAD {applied} differs from the tested tree {tree}; the apply was undone"
    record["head"] = new_head
    record["merged"] = True
    return None
