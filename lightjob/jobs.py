import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import traceback
from contextlib import suppress
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path

from . import context, inspecting, judge, lint, merging
from .store import (LightjobError, Store, read_json, replace_with_retry, sha256_bytes, sha256_file, write_atomic,
                    write_json)


RULES = (
    "English only.",
    "No comments and no docstrings, unless the gate says `comments: allowed`.",
    "No skipped tests, no special cases for tests, no TODOs.",
    "The judge mutates added lines in a language lightjob can mutate and tries at most the `mutants` number of "
    "the gate; each mutant your tests let survive is an open item that blocks a pass until the judge accepts it. "
    "Write tests that fail when any added line changes.",
    "Every number written comes from a command that was run.",
    "Each deviation names the requirement or edge case it touches (`R<n>` or `E<n>`), or `none`.",
    "Commit only source files, and no merge commits; a full gate run with uncommitted changes backs no delivery.",
    "Never change the job's repository itself; work in a clone.",
    "Keep your clone outside temporary folders, for example under your home folder; job_resume warns about a "
    "clone in a temporary folder.",
    "Iterate with job_gate; run it with full=true once before delivering.",
    "Run the gate with job_gate; do not read full logs.",
)
SPEC_KEYS = ("path", "rel", "sha256", "commit_sha256")
FINAL_MESSAGE = "Final message: the delivery sha256, the gate result, the deviations. Nothing else."
GATE_TAIL = 30
EVIDENCE_WHY = 20
DIRTY_NAMES = 10
DEVIATIONS = re.compile(r"(?m)^## Deviations[ \t]*\r?$")
HEARTBEAT_SECONDS = 5
STALE_SECONDS = 60
READ_SECONDS = 1.0
READ_PAUSE = 0.05
POLL_SECONDS = 0.1
WAIT_MAX = 110
LOG_TAIL = 20
TITLE_CUT = 200
QUESTION_CUT = 200
REASON_CUT = 300
ITEM_CUT = 160
NOTE_MAX = 1000
NOTE_WINDOW = 5
NOTE_NAME = re.compile(r"\d{8}T\d{12}-[0-9a-f]{8}\.json")
NOTES_RULE = ("Notes are context only; the spec and its versions decide. "
              "Change a requirement with job_answer and a new spec version.")
ITEM_LIMIT = 20
REF_LIMIT = 10
UNREAD_JOB = "a job file could not be read, so the clone may be the repository of that job"
PACKAGE_PARENT = Path(__file__).resolve().parent.parent


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def cut(text, limit):
    return text if len(text) <= limit else text[:limit - 3] + "..."


def same_path(a, b):
    return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))


def unsaved_work(path, places):
    clone = Path(os.path.normcase(str(Path(path).resolve())))
    for place in places:
        held = Path(os.path.normcase(str(Path(place).resolve())))
        if clone == held or clone in held.parents:
            return "holds a job's repository or the state directory"
    status = judge.git_probe(["status", "--porcelain", "--untracked-files=all", "--", ".",
                              ":(exclude,glob)**/__pycache__/*.pyc"], path)
    count = judge.git_probe(["rev-list", "--count", "--all", "--not", "HEAD", "--remotes"], path)
    if status is None or count is None:
        return "git could not read it"
    if status:
        return "untracked files"
    return "commits on another branch, tag or stash" if count != "0" else None


def _number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value < float("inf"):
        raise LightjobError(f"{name} must be a positive number, got {value!r}")
    return value


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise LightjobError(f"{name} must be a non-empty string")
    return value.strip()


def is_draft(value):
    return (isinstance(value, dict) and type(value.get("warnings")) is int
            and all(isinstance(value.get(key), str) for key in ("repo", "rel", "linted")))


def dirty_files(clone):
    return judge.git(["diff", "--name-only", "HEAD"], cwd=clone).stdout.splitlines()


def merged_head(job):
    return next((m["head"] for m in job.get("merges", []) if m["merged"]), None)


def paid_unmerged(job):
    return job["payment"] is not None and (job.get("merge_due", False) or job.get("closed") is not None)


def _reject_symlinks(root, label):
    for dirpath, dirnames, filenames in os.walk(root):
        for name in (*dirnames, *filenames):
            entry = Path(dirpath) / name
            if entry.is_symlink():
                raise LightjobError(f"{label} {root} contains a symlink: {entry.relative_to(root).as_posix()}")


class JudgingExists(LightjobError):
    pass


def child_options():
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW
        return [{"creationflags": flags | subprocess.CREATE_BREAKAWAY_FROM_JOB}, {"creationflags": flags}]
    return [{"start_new_session": True}]


def read_status(path, seconds=READ_SECONDS):
    deadline = time.monotonic() + seconds
    while True:
        try:
            return read_json(path)
        except FileNotFoundError:
            return None
        except (ValueError, PermissionError):
            if time.monotonic() >= deadline:
                return {}
            time.sleep(READ_PAUSE)


def update_status(path, **fields):
    status = read_status(path)
    if status is not None:
        write_atomic(path, json.dumps({**status, **fields}).encode("utf-8"))


def locked(method):
    @wraps(method)
    def run(self, *args, **kwargs):
        with self.store.lock():
            return method(self, *args, **kwargs)
    return run


class Lightjob:
    def __init__(self, root):
        self.store = Store(root)
        self.popen = subprocess.Popen
        self.clock = lambda: datetime.now(timezone.utc)
        self.children = {}
        self.stale_seconds = STALE_SECONDS
        self.temp_root = tempfile.gettempdir()


    def post(self, spec, repo, commit, bounty, title, holdout=None):
        title = _text(title, "title")
        bounty = _number(bounty, "bounty")
        checked_holdout = None
        if holdout is not None:
            if not isinstance(holdout, list) or not holdout or not all(isinstance(c, str) and c.strip() for c in holdout):
                raise LightjobError("holdout must be a non-empty list of command strings")
            checked_holdout = [c.strip() for c in holdout]
        repo_path = self._repo(repo)
        version = self.check_spec(repo_path, commit, spec)
        warnings = self.warnings(repo_path, version)

        with self.store.lock():
            job_id = self.store.new_job_id()
            job = {
                "id": job_id,
                "title": title,
                "bounty": bounty,
                "repo": str(repo_path),
                "commit": version["commit"],
                "spec": {key: version[key] for key in SPEC_KEYS},
                "versions": [version],
                "created": version["pinned"],
                "deliveries": [],
                "verdicts": [],
                "payment": None,
            }
            if checked_holdout is not None:
                job["holdout"] = checked_holdout
            self.store.save_job(job)
        answer = {**self.summary(job), "warnings": warnings, "clear_safe": True}
        draft = self.draft_path(repo_path, version["rel"])
        try:
            os.remove(draft)
        except FileNotFoundError:
            pass
        except OSError:
            answer["draft_left"] = str(draft)
        return answer

    def draft_path(self, repo_path, rel):
        key = sha256_bytes(f"{os.path.normcase(str(repo_path))}\n{rel}".encode("utf-8"))
        return self.store.root / "drafts" / f"{key}.json"

    def drafts(self, repo=None):
        folder = self.store.root / "drafts"
        found = []
        if folder.is_dir():
            for path in folder.glob("*.json"):
                try:
                    draft = read_json(path)
                except ValueError:
                    continue
                if not is_draft(draft) or (repo is not None and not same_path(draft["repo"], repo)):
                    continue
                if not (Path(draft["repo"]) / draft["rel"]).is_file():
                    draft["missing"] = True
                found.append(draft)
        found.sort(key=lambda d: (d["linted"], d["repo"], d["rel"]))
        return found

    @staticmethod
    def _repo(repo):
        repo_path = Path(_text(repo, "repo")).resolve()
        if not repo_path.is_dir():
            raise LightjobError(f"repo {repo_path} is not a directory; give the path of a git working tree")
        top = judge.git(["rev-parse", "--show-toplevel"], cwd=repo_path, check=False)
        if top.returncode != 0:
            raise LightjobError(f"repo {repo_path} is not a git repository; give the path of a git working tree")
        return Path(top.stdout.strip()).resolve()

    @staticmethod
    def _commit(repo_path, commit):
        resolved = judge.git(["rev-parse", "--verify", "--quiet", _text(commit, "commit") + "^{commit}"],
                             cwd=repo_path, check=False)
        if resolved.returncode != 0:
            raise LightjobError(f"commit {commit!r} does not exist in {repo_path}; give a commit sha or ref")
        return resolved.stdout.strip()

    @staticmethod
    def _spec_file(repo_path, spec):
        spec_path = Path(_text(spec, "spec"))
        if not spec_path.is_absolute():
            spec_path = repo_path / spec_path
        spec_path = spec_path.resolve()
        try:
            rel = spec_path.relative_to(repo_path).as_posix()
        except ValueError:
            raise LightjobError(f"spec {spec_path} is not inside the repository {repo_path}") from None
        if not spec_path.is_file():
            raise LightjobError(f"spec {spec_path} is not a file")
        return spec_path, rel

    @staticmethod
    def warnings(repo_path, version):
        return lint.lint(repo_path, version["commit"], version["rel"], Path(version["path"]).read_bytes())

    def lint(self, spec, repo, commit):
        repo_path = self._repo(repo)
        sha = self._commit(repo_path, commit)
        spec_path, rel = self._spec_file(repo_path, spec)
        warnings = lint.lint(repo_path, sha, rel, spec_path.read_bytes())
        draft = {"repo": str(repo_path), "rel": rel, "commit": sha,
                 "linted": self.clock().isoformat(timespec="microseconds"), "warnings": len(warnings)}
        write_atomic(self.draft_path(repo_path, rel), json.dumps(draft).encode("utf-8"))
        return warnings

    def check_spec(self, repo_path, commit, spec):
        sha = self._commit(repo_path, commit)
        spec_path, rel = self._spec_file(repo_path, spec)
        blob = judge.git(["cat-file", "-e", f"{sha}:{rel}"], cwd=repo_path, check=False)
        if blob.returncode != 0:
            raise LightjobError(f"spec {rel} is not in commit {sha}; commit the spec, then post that commit")
        self._spec_matches_commit(repo_path, sha, rel)
        committed = self._committed_spec(repo_path, sha, rel)
        text = committed.decode("utf-8", errors="replace")
        faults = lint.spec_faults(repo_path, sha, text)
        if faults:
            raise LightjobError(faults[0])
        return {"rel": rel, "path": str(spec_path), "commit": sha, "sha256": sha256_file(spec_path),
                "commit_sha256": sha256_bytes(committed), "pinned": now()}

    @staticmethod
    def versions(job):
        if "versions" in job:
            return job["versions"]
        return [{**job["spec"], "commit": job["commit"], "pinned": job["created"]}]

    def stamp(self, job):
        return {"state": self.state(job), "rounds": len(job["deliveries"]), "spec_version": len(self.versions(job))}

    def note(self, job_id, text):
        job = self.store.load_job(str(job_id))
        text = _text(text, "text")
        if len(text) > NOTE_MAX:
            raise LightjobError(f"text must be at most {NOTE_MAX} characters")
        name = self.clock().strftime("%Y%m%dT%H%M%S%f") + "-" + secrets.token_hex(4)
        record = {"id": name, "text": text, "written": now(), "stamp": self.stamp(job)}
        path = self.store.job_dir(job["id"]) / "notes" / f"{name}.json"
        write_json(path, record)
        return record

    def notes(self, job):
        folder = self.store.job_dir(job["id"]) / "notes"
        if not folder.is_dir():
            return []
        found = []
        for path in sorted(folder.glob("*.json"), key=lambda p: p.name):
            if not NOTE_NAME.fullmatch(path.name):
                continue
            try:
                record = read_json(path)
            except (OSError, ValueError):
                continue
            if isinstance(record, dict):
                found.append(record)
        return found

    def resume_notes(self, job):
        notes = self.notes(job)
        stamp = self.stamp(job)
        shown = [{"written": n["written"], "text": n["text"], "stamp": n["stamp"], "stale": n["stamp"] != stamp}
                 for n in reversed(notes[-NOTE_WINDOW:])]
        return shown, len(notes) - len(shown)

    @locked
    def question(self, job_id, text):
        job = self._unpaid_job(job_id)
        questions = job.setdefault("questions", [])
        record = {"id": f"q{len(questions) + 1}", "text": _text(text, "text"), "asked": now(), "answer": None}
        questions.append(record)
        self.store.save_job(job)
        return {"job": job["id"], "question": record}

    def answer(self, job_id, question, text, spec=None, commit=None):
        job = self._unpaid_job(job_id)
        text = _text(text, "text")
        if (spec is None) != (commit is None):
            raise LightjobError("spec and commit go together: give both for a new spec version, or neither")
        self._unanswered(job, question)
        if spec is None:
            return self._save_answer(job["id"], question, text, None)
        version = self.check_spec(Path(job["repo"]), commit, spec)
        warnings = self.warnings(Path(job["repo"]), version)
        return {**self._save_answer(job["id"], question, text, version), "warnings": warnings}

    @staticmethod
    def _unanswered(job, question):
        record = next((q for q in job.get("questions", []) if q["id"] == question), None)
        if record is None:
            raise LightjobError(f"job {job['id']} has no question {question!r}")
        if record["answer"] is not None:
            raise LightjobError(f"question {question} of job {job['id']} is already answered")
        return record

    @locked
    def _save_answer(self, job_id, question, text, version):
        job = self._unpaid_job(job_id)
        record = self._unanswered(job, question)
        versions = self.versions(job)
        answer = {"text": text, "answered": now(), "version": len(versions)}
        if version is not None:
            job["versions"] = [*versions, version]
            job["commit"] = version["commit"]
            job["spec"] = {key: version[key] for key in SPEC_KEYS}
            answer["version"] = len(job["versions"])
            (self.store.job_dir(job["id"]) / "mutants.json").unlink(missing_ok=True)
        record["answer"] = answer
        self.store.save_job(job)
        return {"job": job["id"], "question": record, "version": answer["version"]}

    def _unpaid_job(self, job_id):
        job = self._open_job(job_id)
        if job["payment"] is not None:
            raise LightjobError(f"job {job['id']} is paid and closed; post a new job for more work")
        return job

    @staticmethod
    def open_questions(job):
        return [q["id"] for q in job.get("questions", []) if q["answer"] is None]

    @staticmethod
    def _committed_spec(repo, sha, rel):
        proc = subprocess.run(["git", "show", f"{sha}:{rel}"], cwd=repo,
                                    stdin=subprocess.DEVNULL, capture_output=True, **judge.no_window())
        if proc.returncode != 0:
            raise LightjobError(f"cannot read {rel} at {sha}: {proc.stderr.decode(errors='replace').strip()}")
        return proc.stdout

    @staticmethod
    def _spec_matches_commit(repo, sha, rel):
        diff = judge.git(["diff", "--quiet", sha, "--", rel], cwd=repo, check=False)
        if diff.returncode != 0:
            raise LightjobError(
                f"the spec file {rel} on disk differs from its version in commit {sha}; "
                "commit the spec and post that commit, or restore the file"
            )


    def close(self, job_id, reason, paused=False):
        summary = self._save_close(job_id, reason, paused)
        return {**summary, **self._free_warm(summary["id"])}

    @locked
    def _save_close(self, job_id, reason, paused):
        job = self.store.load_job(str(job_id))
        self._not_judging(job)
        reason = _text(reason, "reason")
        if not isinstance(paused, bool):
            raise LightjobError(f"paused must be true or false, got {paused!r}")
        state = self.state(job)
        due = state == "paid" and job.get("merge_due", False)
        if state in ("paid", "closed") and not due:
            raise LightjobError(f"job {job['id']} is {state}; only a job that is neither paid nor closed, or a paid "
                                "job whose merge is due, can be closed")
        if due and paused:
            raise LightjobError(f"job {job['id']} is paid; a paid job cannot be paused, only closed without a merge")
        if due:
            job["merge_due"] = False
        job["closed"] = {"reason": reason, "closed": now()}
        if paused:
            job["closed"]["paused"] = True
        self.store.save_job(job)
        return self.summary(job)

    @locked
    def reopen(self, job_id):
        job = self.store.load_job(str(job_id))
        state = self.state(job)
        if state != "closed":
            raise LightjobError(f"job {job['id']} is {state}; only a paused job that is closed can be reopened")
        closed = job["closed"]
        if closed.get("paused") is not True:
            raise LightjobError(f"job {job['id']} is closed, not paused; close it with paused true to reopen it later")
        job["reopened"] = [*job.get("reopened", []), {**closed, "reopened": now()}]
        del job["closed"]
        self.store.save_job(job)
        return self.summary(job)

    remove_tree = staticmethod(merging.remove_tree)

    def load_jobs(self):
        loaded = []
        broken = []
        for job_id in self.store.job_ids():
            try:
                job = self.store.load_job(job_id)
                if not isinstance(job, dict):
                    raise ValueError("job.json is not a JSON object")
                loaded.append((job_id, job))
            except (LightjobError, OSError, ValueError) as exc:
                broken.append({"job": job_id, "error": str(exc)})
        return loaded, {"broken": broken} if broken else {}

    def _free_warm(self, job_id):
        warm = self.store.job_dir(str(job_id)) / "warm"
        if not warm.exists():
            return {"freed_bytes": 0}
        size = merging.tree_bytes(warm)
        failure = self.remove_tree(warm)
        if failure:
            return {"freed_bytes": 0, "cleanup": failure}
        return {"freed_bytes": size}

    def prune(self, dry_run=False, clones=False, budget=None):
        if not isinstance(dry_run, bool):
            raise LightjobError("dry_run must be true or false")
        if not isinstance(clones, bool):
            raise LightjobError("clones must be true or false")
        if budget is not None and (isinstance(budget, bool) or not isinstance(budget, (int, float)) or not (budget > 0)):
            raise LightjobError("budget must be a positive number")
        started = time.monotonic()
        pruned = []
        errors = []
        kept = []
        seen_clones = set()
        loaded, broken = self.load_jobs()
        if clones:
            for job_id, job in loaded:
                state = self.state(job)
                paused = (job.get("closed") or {}).get("paused")
                if state not in ("paid", "closed") or paused or paid_unmerged(job):
                    record = self.clone_record(job_id)
                    if record is not None:
                        seen_clones.add(os.path.normcase(str(Path(record["path"]).resolve())))
        pending = []
        for job_id, job in loaded:
            state = self.state(job)
            if state not in ("paid", "closed") or (job.get("closed") or {}).get("paused"):
                continue
            job_dir = self.store.job_dir(job_id)
            targets = [("work", job_dir / "work"), ("warm", job_dir / "warm")]
            if clones and state == "paid" and not paid_unmerged(job):
                info = self.resume_clone(job, "paid")
                if (info is not None and info["exists"] and info["dirty"] is False
                        and info["undelivered"] == 0 and not same_path(info["path"], job["repo"])):
                    key = os.path.normcase(str(Path(info["path"]).resolve()))
                    if key not in seen_clones:
                        seen_clones.add(key)
                        why = unsaved_work(info["path"], [self.store.root, *(other["repo"] for _, other in loaded)])
                        if broken and why is None:
                            why = UNREAD_JOB
                        if why:
                            kept.append({"job": job_id, "path": info["path"], "why": why})
                        else:
                            targets.append(("clone", Path(info["path"])))
            for kind, target in targets:
                if target.is_dir():
                    pending.append((job_id, kind, target))
        remaining = 0
        for index, (job_id, kind, target) in enumerate(pending):
            if budget is not None and time.monotonic() - started >= budget:
                remaining = len(pending) - index
                break
            size = merging.tree_bytes(target)
            if not dry_run:
                failure = self.remove_tree(target)
                if failure:
                    errors.append({"job": job_id, "path": str(target), "error": failure})
                    continue
            pruned.append({"job": job_id, "kind": kind, "path": str(target), "bytes": size})
        pruned_drafts = 0
        drafts_dir = self.store.root / "drafts"
        if remaining == 0 and drafts_dir.is_dir():
            for path in sorted(drafts_dir.glob("*.json")):
                try:
                    draft = read_json(path)
                except ValueError:
                    continue
                if not isinstance(draft, dict) or "repo" not in draft or "rel" not in draft:
                    continue
                if not (Path(draft["repo"]) / draft["rel"]).is_file():
                    if not dry_run:
                        try:
                            path.unlink()
                        except OSError as exc:
                            errors.append({"job": "draft", "path": str(path), "error": str(exc)})
                            continue
                    pruned_drafts += 1
        result = {
            "dry_run": dry_run,
            "jobs": len({item["job"] for item in pruned}),
            "dirs": len(pruned),
            "bytes": sum(item["bytes"] for item in pruned),
            "pruned": pruned,
            "errors": errors,
            **broken,
        }
        if kept:
            result["kept"] = kept
        if pruned_drafts:
            result["drafts"] = pruned_drafts
        if remaining:
            result["stopped"] = True
            result["remaining"] = remaining
        return result

    def _open_job(self, job_id):
        job = self.store.load_job(str(job_id))
        if job.get("closed") is not None:
            raise LightjobError(f"job {job['id']} is closed: {job['closed']['reason']}")
        return job

    def deliver(self, job_id, directory=None, clone=None, notes=None, evidence=None):
        if directory is not None and clone is not None:
            raise LightjobError("give dir or clone with notes, not both")
        if clone is not None:
            return self.deliver_clone(job_id, clone, notes, evidence=evidence)
        if notes is not None:
            raise LightjobError("notes goes with clone; a dir delivery holds its own notes.md")
        if evidence is not None:
            raise LightjobError("evidence goes with clone; a dir delivery holds its own evidence/")
        if directory is None:
            raise LightjobError("give dir (the delivery directory) or clone (your git clone) with notes")
        return self._deliver_dir(job_id, directory, {})

    def deliver_clone(self, job_id, clone, notes, evidence=None):
        job = self._deliverable(job_id)
        path = self._clone(job, clone, "clone")
        head = judge.git(["rev-parse", "HEAD"], cwd=path).stdout.strip()
        if head == job["commit"]:
            raise LightjobError(f"clone {path} has nothing committed: HEAD is the base commit {head}; "
                                "commit your work, then deliver")
        merge = judge.git(["rev-list", "--merges", "--max-count=1", f"{job['commit']}..{head}"], cwd=path).stdout.strip()
        if merge:
            raise LightjobError(f"clone {path} has the merge commit {merge} between the base commit {job['commit']} and "
                                "HEAD, and git format-patch leaves its changes out; rebase your work onto the base "
                                "commit, then deliver")
        dirty = dirty_files(path)
        if dirty:
            more = f" and {len(dirty) - DIRTY_NAMES} more" if len(dirty) > DIRTY_NAMES else ""
            raise LightjobError(f"clone {path} has uncommitted changes to tracked files: "
                                f"{', '.join(dirty[:DIRTY_NAMES])}{more}; commit or restore them, then deliver")
        if not isinstance(notes, str) or not notes.strip():
            raise LightjobError("notes is empty; give the text of notes.md: what was built, the gate result "
                                "and a ## Deviations section")
        if not DEVIATIONS.search(notes):
            raise LightjobError("notes has no ## Deviations heading; add one, with none under it if there are none")
        evidence_path = None
        if evidence is not None:
            evidence_path = Path(_text(evidence, "evidence")).resolve()
            if not evidence_path.is_dir():
                raise LightjobError(f"evidence {evidence_path} is not a directory")
            _reject_symlinks(evidence_path, "evidence")
        run = self.gate_run(job["id"], path, head)
        if run is None:
            raise LightjobError(f"no job_gate with full=true ran on clone {path} at its HEAD {head}; "
                                f"call job_gate(job=\"{job['id']}\", dir=<your clone>, full=true), then deliver")
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "delivery"
            judge.git(["format-patch", "--binary", "--quiet", f"{job['commit']}..HEAD", "-o", str(out / "patches")], cwd=path)
            write_atomic(out / "notes.md", notes.encode("utf-8"))
            write_atomic(out / "gate.log", self.gate_log(run))
            if evidence_path is not None:
                shutil.copytree(evidence_path, out / "evidence")
            delivered = self._deliver_dir(job["id"], str(out), {"clone": str(path), "head": head}, job["commit"])
        self._record_clone(job["id"], path, head)
        return delivered

    @staticmethod
    def gate_log(run):
        parts = []
        for row in run["commands"]:
            text = Path(row["log"]).read_bytes()
            if text and not text.endswith(b"\n"):
                text += b"\n"
            parts.append(f"$ {row['command']}\n[exit code {row['exit_code']}]\n".encode("utf-8") + text)
        return b"".join(parts)

    def gate_run(self, job_id, clone, head):
        root = self.store.job_dir(job_id) / "gates"
        folders = [p for p in root.iterdir() if p.name.isdigit()] if root.is_dir() else []
        for folder in sorted(folders, key=lambda p: int(p.name), reverse=True):
            record = folder / "run.json"
            if not record.is_file():
                continue
            run = read_json(record)
            if run["clone"] == str(clone) and run["head"] == head and not run.get("dirty"):
                return run
        return None

    def _max_rounds(self, job):
        try:
            committed = self._committed_spec(job["repo"], job["commit"], job["spec"]["rel"])
            return judge.parse_spec(committed.decode("utf-8", errors="replace")).max_rounds
        except LightjobError:
            return None

    def _deliverable(self, job_id):
        job = self._unpaid_job(job_id)
        self._not_judging(job)
        head = merged_head(job)
        if head is not None:
            raise LightjobError(f"job {job['id']} is already merged at HEAD {head}; post a new job for more work")
        limit = self._max_rounds(job)
        if limit is not None and len(job["deliveries"]) >= limit:
            raise LightjobError(
                f"job {job['id']} reached max-rounds ({limit}); escalate to the poster to close or raise "
                "max-rounds via job_answer with a new spec version"
            )
        return job

    def _deliver_dir(self, job_id, directory, extra, base=None):
        job = self._deliverable(job_id)
        source = Path(_text(directory, "dir")).resolve()
        if not source.is_dir():
            raise LightjobError(f"dir {source} is not a directory; give the delivery directory")
        _reject_symlinks(source, "dir")
        if not sorted((source / "patches").glob("*.patch")):
            raise LightjobError(f"{source} has no patches/*.patch; write them with git format-patch <base>..HEAD")
        if not (source / "notes.md").is_file():
            raise LightjobError(f"{source} has no notes.md; add one with what was built and any deviations")

        fresh = self.store.job_dir(job["id"]) / "deliveries" / f".new-{secrets.token_hex(4)}"
        try:
            packed = {"sha256": self._pack(source, fresh), "source": str(source), **extra}
            return self._save_delivery(job["id"], fresh, packed, base)
        except BaseException:
            self.remove_tree(fresh)
            raise

    @staticmethod
    def _pack(source, target):
        files = target / "files"
        shutil.copytree(source, files)
        tar_path = target / "delivery.tar"
        with tarfile.open(tar_path, "w") as tar:
            for path in sorted(p for p in files.rglob("*") if p.is_file()):
                tar.add(path, arcname=path.relative_to(files).as_posix(), recursive=False)
        digest = sha256_file(tar_path)
        write_atomic(target / "delivery.sha256", f"{digest}  delivery.tar\n".encode("utf-8"))
        return digest

    @locked
    def _save_delivery(self, job_id, fresh, fields, base):
        job = self._deliverable(job_id)
        if base not in (None, job["commit"]):
            raise LightjobError(f"job {job['id']} moved from base commit {base} to {job['commit']} while the patches "
                                f"were made; rebase your work onto {job['commit']}, run job_gate with full=true, then "
                                "deliver")
        n = len(job["deliveries"]) + 1
        target = fresh.with_name(str(n))
        if target.exists():
            replace_with_retry(target, fresh.with_name(f"{n}.unrecorded-{secrets.token_hex(4)}"))
        replace_with_retry(fresh, target)
        delivery = {"n": n, "tar": str(target / "delivery.tar"), "files": str(target / "files"),
                    "delivered": now(), "version": len(self.versions(job)), **fields}
        job["deliveries"].append(delivery)
        self.store.save_job(job)
        return {"job": job["id"], "delivery": delivery, "clear_safe": True}


    def _judge_inputs(self, job, delivery):
        n = delivery["n"]
        report_path = self.store.report_path(job["id"], n)
        if report_path.exists():
            raise LightjobError(
                f"delivery {n} of job {job['id']} is already judged ({report_path}); "
                "a new round needs a new delivery"
            )
        versions = self.versions(job)
        number = delivery.get("version", 1)
        spec = versions[number - 1]
        if number == len(versions):
            path = job["spec"]["path"]
            current = sha256_file(path) if Path(path).is_file() else "missing"
            if current != spec["sha256"]:
                raise LightjobError(
                    f"spec sha256 mismatch: {path} is now {current}, the job was posted with "
                    f"{spec['sha256']}; restore the spec or post a new job"
                )
            self._spec_matches_commit(job["repo"], spec["commit"], spec["rel"])
        committed = self._committed_spec(job["repo"], spec["commit"], spec["rel"])
        if sha256_bytes(committed) != spec["commit_sha256"]:
            raise LightjobError(
                f"spec sha256 mismatch: {spec['rel']} at {spec['commit']} is now {sha256_bytes(committed)}, "
                f"the job was posted with {spec['commit_sha256']}"
            )
        tar_sha = sha256_file(delivery["tar"])
        if tar_sha != delivery["sha256"]:
            raise LightjobError(
                f"delivery {n} was altered: its tar hashes to {tar_sha}, recorded {delivery['sha256']}; "
                "deliver a new round instead"
            )
        return report_path, number, spec, committed

    def judge(self, job_id):
        job = self._open_job(job_id)
        delivery = self._latest_delivery(job)
        n = delivery["n"]
        report_path, number, spec, committed = self._judge_inputs(job, delivery)
        job_dir = self.store.job_dir(job["id"])
        extra_logs = []
        if delivery.get("clone") and delivery.get("head"):
            run = self.gate_run(job["id"], delivery["clone"], delivery["head"])
            if run is not None:
                extra_logs.append(" ".join(str(c["seconds"]) for c in run.get("commands", []) if "seconds" in c))
        result = judge.judge_delivery({**job, "commit": spec["commit"]}, delivery,
                                      committed.decode("utf-8", errors="replace"), job_dir / "work", job_dir / "logs" / str(n), job_dir / "warm",
                                      job_dir / "mutants.json", extra_logs=extra_logs)
        report = {
            "job": job["id"],
            "delivery": n,
            "delivery_sha256": delivery["sha256"],
            "spec_sha256": spec["sha256"],
            "spec_version": number,
            "commit": spec["commit"],
            "judged": now(),
            "passed": all(c["passed"] for c in result["checks"].values()),
            **result,
        }
        write_json(report_path, report)
        report["path"] = str(report_path)
        return report


    def status_path(self, job_id, n):
        return self.store.job_dir(job_id) / "judging" / f"{n}.json"

    def _judging(self, job, n):
        if self.store.report_path(job["id"], n).exists():
            return "judged", None
        status = read_status(self.status_path(job["id"], n))
        if status is None:
            return "none", None
        last = status.get("heartbeat", status.get("started", 0))
        if "exit_code" not in status and time.time() - last < self.stale_seconds:
            return "running", status
        return "failed", status

    def judge_state(self, job_id):
        job = self._open_job(job_id)
        return self._judging(job, self._latest_delivery(job)["n"])[0]

    def judging(self, job):
        if not job["deliveries"]:
            return None
        n = job["deliveries"][-1]["n"]
        state, status = self._judging(job, n)
        if state != "running":
            return None
        return {"delivery": n, "seconds": round(time.time() - status.get("started", 0), 1)}

    def _not_judging(self, job):
        running = self.judging(job)
        if running is not None:
            raise LightjobError(
                f"job {job['id']} is judging delivery {running['delivery']} for {running['seconds']} s; "
                "call job_judge to wait for its report, then try again"
            )

    def _spawn(self, command, log):
        options = child_options()
        for number, extra in enumerate(options, start=1):
            try:
                return self.popen(command, cwd=PACKAGE_PARENT, stdin=subprocess.DEVNULL, stdout=log,
                                  stderr=subprocess.STDOUT, **extra)
            except OSError:
                if number == len(options):
                    raise

    def judge_start(self, job_id):
        job = self._open_job(job_id)
        delivery = self._latest_delivery(job)
        n = delivery["n"]
        self._judge_inputs(job, delivery)
        path = self.status_path(job["id"], n)
        path.parent.mkdir(exist_ok=True)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise JudgingExists(f"delivery {n} of job {job['id']} is already being judged; "
                                "call job_judge to wait for its report") from None
        started = time.time()
        with os.fdopen(fd, "wb") as handle:
            handle.write(json.dumps({"started": started}).encode("utf-8"))
        command = [sys.executable, "-m", "lightjob", "--dir", str(self.store.root), "--judge-one", job["id"], str(n)]
        try:
            with open(path.with_suffix(".log"), "wb") as log:
                proc = self._spawn(command, log)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        update_status(path, pid=proc.pid)
        self.children[(job["id"], n)] = proc
        return {"job": job["id"], "delivery": n, "pid": proc.pid, "started": started}

    @staticmethod
    def wait_seconds(value):
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= WAIT_MAX:
            raise LightjobError(f"wait must be a whole number of seconds from 0 to {WAIT_MAX}, got {value!r}")
        return value

    def judge_wait(self, job_id, seconds):
        seconds = self.wait_seconds(seconds)
        deadline = time.monotonic() + seconds
        while True:
            job = self._open_job(job_id)
            n = self._latest_delivery(job)["n"]
            state, status = self._judging(job, n)
            if state == "judged":
                return self._judged(job["id"], n)
            if state == "none":
                raise LightjobError(f"delivery {n} of job {job['id']} is not being judged; job_judge starts it")
            if state == "failed":
                return self._failed(job["id"], n, status)
            if time.monotonic() >= deadline:
                return {"job": job["id"], "delivery": n, "state": "judging",
                        "seconds": round(time.time() - status.get("started", 0), 1)}
            time.sleep(POLL_SECONDS)

    def _judged(self, job_id, n):
        proc = self.children.pop((job_id, n), None)
        if proc is not None:
            proc.wait()
        path = self.store.report_path(job_id, n)
        return {**read_json(path), "path": str(path)}

    def _failed(self, job_id, n, status):
        self.children.pop((job_id, n), None)
        path = self.status_path(job_id, n)
        log = path.with_suffix(".log")
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.is_file() else []
        path.unlink(missing_ok=True)
        return {"job": job_id, "delivery": n, "state": "failed", "failure": status.get("exit_code", "unknown"),
                "log": "\n".join(lines[-LOG_TAIL:])}

    def run_judging(self, job_id, n, seconds=HEARTBEAT_SECONDS):
        path = self.status_path(job_id, n)
        stop = threading.Event()

        def beat():
            while not stop.wait(seconds):
                with suppress(OSError):
                    update_status(path, heartbeat=time.time())

        thread = threading.Thread(target=beat)
        thread.start()
        code = 1
        try:
            print(f"lightjob: judging delivery {n} of job {job_id}", flush=True)
            latest = self._latest_delivery(self.store.load_job(job_id))["n"]
            if latest != n:
                raise LightjobError(f"delivery {n} of job {job_id} is not its latest delivery {latest}")
            report = self.judge(job_id)
            print(f"lightjob: report {report['path']}", flush=True)
            code = 0
        except Exception:
            traceback.print_exc()
        finally:
            stop.set()
            thread.join()
            update_status(path, heartbeat=time.time(), exit_code=code)
        return code


    @locked
    def verdict(self, job_id, passed, reason, answers, delivery=None):
        job = self._open_job(job_id)
        self._not_judging(job)
        given, delivery = delivery, self._latest_delivery(job)
        n = delivery["n"]
        if given is None:
            self._not_waiting(job, n)
        elif type(given) is not int or given != n:
            raise LightjobError(f"delivery must be {n}, the latest delivery of job {job['id']}, got {given!r}")
        if not isinstance(passed, bool):
            raise LightjobError("pass must be true or false")
        if any(v["delivery"] == n for v in job["verdicts"]):
            raise LightjobError(f"delivery {n} of job {job['id']} already has a verdict; a new round needs a new delivery")
        reason = reason.strip() if isinstance(reason, str) else ""
        answers = self._check_answers(answers)
        report_path = self.store.report_path(job["id"], n)
        report = read_json(report_path) if report_path.is_file() else None
        if report is not None:
            ids = {item["id"] for item in report["open_items"]}
            unknown = sorted(set(answers) - ids)
            if unknown:
                raise LightjobError(f"answers name ids not in the report of delivery {n}: {', '.join(unknown)}")
            self._check_evidence_answers(report, answers)

        if passed:
            questions = self.open_questions(job)
            if questions:
                raise LightjobError(f"a pass is refused: open questions: {', '.join(questions)}; answer them with "
                                    "job_answer first")
            if report is None or report["delivery_sha256"] != delivery["sha256"]:
                raise LightjobError(f"no judge report for delivery {n}; call job_judge first")
            failed = [name for name in ("apply", "scope", "gate", "repeat", "evidence", "holdout", "diff", "mutants")
                      if name in report["checks"] and not report["checks"][name]["passed"]]
            if failed:
                raise LightjobError(f"a pass is refused: the {', '.join(failed)} check(s) failed; record a fail instead")
            unreferenced = [item["id"] for item in report["open_items"] if item.get("unreferenced")]
            if unreferenced:
                raise LightjobError(
                    f"a pass is refused: deviations that name no R or E id: {', '.join(unreferenced)}; "
                    "record a fail so the worker names the requirement or edge case each deviation touches"
                )
            missing = [item["id"] for item in report["open_items"] if item["id"] not in answers]
            if missing:
                raise LightjobError(f"a pass is refused: open items without an answer: {', '.join(missing)}")
            rejected = [i for i, a in answers.items() if not a["accept"]]
            if rejected:
                raise LightjobError(f"a pass is refused: open items not accepted: {', '.join(sorted(rejected))}")
        elif not reason:
            raise LightjobError("a fail needs a non-empty reason, which the worker sees in job_status")

        record = {
            "delivery": n,
            "delivery_sha256": delivery["sha256"],
            "pass": passed,
            "reason": reason,
            "answers": [{"id": i, **a} for i, a in answers.items()],
            "decided": now(),
        }
        job["verdicts"].append(record)
        self.store.save_job(job)
        answer = {"job": job["id"], "verdict": record}
        if not passed:
            answer["clear_safe"] = True
        return answer

    def _not_waiting(self, job, n):
        if self.store.report_path(job["id"], n).is_file():
            return
        decided = {v["delivery"] for v in job["verdicts"]}
        waiting = [d["n"] for d in job["deliveries"]
                   if d["n"] not in decided and self.store.report_path(job["id"], d["n"]).is_file()]
        if waiting:
            raise LightjobError(f"delivery {waiting[-1]} of job {job['id']} is judged and has no verdict, but delivery {n} "
                                f"came after it and is not judged; give delivery ({n}) to record a verdict for it")

    @staticmethod
    def _check_evidence_answers(report, answers):
        for item in report["open_items"]:
            answer = answers.get(item["id"])
            if item["kind"] != "evidence" or answer is None or not answer["accept"]:
                continue
            why = answer["why"]
            if len(why) < EVIDENCE_WHY or why.casefold() == item["text"].strip().casefold():
                raise LightjobError(
                    f"answer {item['id']}: accepting the evidence {item['file']} needs a why of at least "
                    f"{EVIDENCE_WHY} characters that says what the file shows, not the line's description"
                )

    @staticmethod
    def _check_answers(answers):
        if answers is None:
            return {}
        if not isinstance(answers, list):
            raise LightjobError("answers must be a list of {id, accept, why} objects")
        checked = {}
        for answer in answers:
            if not isinstance(answer, dict) or not isinstance(answer.get("id"), str):
                raise LightjobError("each answer must be an object with a string id, accept and why")
            if answer["id"] in checked:
                raise LightjobError(f"open item {answer['id']} is answered twice")
            if not isinstance(answer.get("accept"), bool):
                raise LightjobError(f"answer {answer['id']}: accept must be true or false")
            why = answer.get("why")
            if not isinstance(why, str) or not why.strip():
                raise LightjobError(f"answer {answer['id']}: why must be a non-empty string")
            checked[answer["id"]] = {"accept": answer["accept"], "why": why.strip()}
        return checked


    def pay(self, job_id):
        with self.store.lock():
            job = self._open_job(job_id)
            self._not_judging(job)
            if job["payment"] is not None:
                raise LightjobError(f"job {job['id']} is already paid: {job['payment']}")
            delivery = self._latest_delivery(job)
            if not self._passing(job, delivery):
                raise LightjobError(
                    f"job {job['id']} has no passing verdict for its latest delivery {delivery['n']} "
                    f"({delivery['sha256']}); judge it and record a pass first"
                )
            payment = {"job": job["id"], "title": job["title"], "amount": job["bounty"],
                       "delivery": delivery["n"], "delivery_sha256": delivery["sha256"], "paid": now()}
            ledger = self.store.load_ledger()
            same = [p for p in ledger["payments"]
                    if all(p.get(key) == payment[key] for key in ("job", "delivery_sha256"))]
            if same:
                payment = same[0]
            else:
                ledger["payments"].append(payment)
                self.store.save_ledger(ledger)
            job["payment"] = payment
            job["merge_due"] = not any(m["merged"] for m in job.get("merges", []))
            self.store.save_job(job)
        return {**payment, **self._free_warm(job["id"])}


    @staticmethod
    def _passing(job, delivery):
        return any(v["delivery"] == delivery["n"] and v["delivery_sha256"] == delivery["sha256"] and v["pass"]
                   for v in job["verdicts"])

    def merge(self, job_id):
        job = self._open_job(job_id)
        self._not_judging(job)
        merges = job.get("merges", [])
        head = merged_head(job)
        if head is not None:
            raise LightjobError(f"job {job['id']} is already merged at HEAD {head}; a job is merged once")
        delivery = self._latest_delivery(job)
        n = delivery["n"]
        if not self._passing(job, delivery):
            raise LightjobError(f"job {job['id']} cannot be merged: its latest delivery {n} ({delivery['sha256']}) "
                                "has no passing verdict; judge it and record a pass first")
        tar_sha = sha256_file(delivery["tar"])
        if tar_sha != delivery["sha256"]:
            raise LightjobError(f"job {job['id']} cannot be merged: delivery {n} was altered: its tar hashes to "
                                f"{tar_sha}, recorded {delivery['sha256']}")
        number = delivery.get("version", 1)
        spec = self.versions(job)[number - 1]
        committed = self._committed_spec(job["repo"], spec["commit"], spec["rel"])
        if sha256_bytes(committed) != spec["commit_sha256"]:
            raise LightjobError(f"job {job['id']} cannot be merged: spec sha256 mismatch: {spec['rel']} at "
                                f"{spec['commit']} is now {sha256_bytes(committed)}, the job was posted with "
                                f"{spec['commit_sha256']}")
        root = self.store.job_dir(job["id"]) / "merges"
        root.mkdir(exist_ok=True)
        attempt = Path(tempfile.mkdtemp(prefix=f"{len(merges) + 1}-", dir=root))
        result = merging.merge_delivery(job, delivery, committed.decode("utf-8", errors="replace"), attempt)
        return self._save_merge(job["id"], {"delivery": n, "delivery_sha256": delivery["sha256"],
                                            "spec_version": number, **result, "attempted": now()})

    @locked
    def _save_merge(self, job_id, fields):
        job = self.store.load_job(job_id)
        merges = job.get("merges", [])
        record = {"attempt": len(merges) + 1, **fields}
        job["merges"] = [*merges, record]
        if record["merged"]:
            job["merge_due"] = False
        self.store.save_job(job)
        answer = {"job": job["id"], **record}
        if record["merged"]:
            answer["clear_safe"] = True
        return answer

    def brief(self, job_id):
        job = self.store.load_job(str(job_id))
        spec = job["spec"]
        committed = self._committed_spec(job["repo"], job["commit"], spec["rel"])
        if sha256_bytes(committed) != spec["commit_sha256"]:
            raise LightjobError(
                f"spec sha256 mismatch: {spec['rel']} at {job['commit']} is now {sha256_bytes(committed)}, "
                f"the job was posted with {spec['commit_sha256']}"
            )
        text = committed.decode("utf-8", errors="replace")
        gate = judge.parse_spec(text)
        parsed = judge.parse_brief(text)
        patches = f"git format-patch {job['commit']}..HEAD"
        gate_brief = {"commands": gate.commands, "timeout": gate.timeout, "warm": gate.warm, "keep": gate.keep,
                      "siblings": gate.siblings, "comments_allowed": gate.comments_allowed, "fast": gate.fast,
                      "mutants": "off" if gate.mutants is None else gate.mutants,
                      "merge": judge.parse_merge(text) or gate.commands}
        if gate.max_rounds is not None:
            gate_brief["max_rounds"] = gate.max_rounds
        if gate.max_diff is not None:
            gate_brief["max_diff"] = gate.max_diff
        refs = context.parse_context(text)
        extra = {} if refs is None else {"context": context.context_items(job["repo"], job["commit"], refs)}
        if job.get("questions"):
            extra["questions"] = self.question_rows(job)
        if len(self.versions(job)) > 1:
            extra["versions"] = self.version_rows(job)
        evidence = judge.parse_evidence(text)
        directory = {"patches/": patches, "notes.md": "what was built, the gate result and a Deviations section",
                     "gate.log": "the output of the gate commands"}
        files = "notes.md and gate.log"
        if evidence is not None:
            extra["evidence"] = {"directory": judge.EVIDENCE_DIR, "files": evidence}
            directory[judge.EVIDENCE_DIR] = "each file the evidence block lists, at its path under evidence/"
            files = f"notes.md, gate.log and {judge.EVIDENCE_DIR} with " + ", ".join(i["file"] for i in evidence)
        return {
            "job": job["id"],
            "title": job["title"],
            "state": self.state(job),
            "repo": job["repo"],
            "commit": job["commit"],
            "base": job["commit"],
            "spec_sha256": spec["sha256"],
            "requirements": parsed["requirements"],
            "edge_cases": parsed["edge_cases"],
            "examples": parsed["examples"],
            "scope": gate.scope,
            "gate": gate_brief,
            "env": judge.parse_env(text),
            **extra,
            "rules": list(RULES),
            "deliver": {
                "clone": {
                    "call": {"tool": "job_deliver", "arguments": {
                        "job": job["id"], "clone": "<your clone>",
                        "notes": "<notes.md: what was built, the gate result and a ## Deviations section>"}},
                    "needs": "your work committed, no uncommitted change to a tracked file, and job_gate with "
                             "full=true run on the clone at its HEAD",
                    "writes": {"patches/": patches, "notes.md": "notes",
                               "gate.log": "the logs of that job_gate run"},
                },
                "directory": directory,
                "patches": patches,
                "call": {"tool": "job_deliver", "arguments": {"job": job["id"], "dir": "<the delivery directory>"}},
                "text": f"Build on commit {job['commit']}. Deliver from your clone: commit your work, call "
                        f"job_gate(job=\"{job['id']}\", dir=<your clone>, full=true) at that HEAD, then call "
                        f"job_deliver(job=\"{job['id']}\", clone=<your clone>, notes=<notes.md text with a "
                        f"## Deviations section>); lightjob writes patches/ from {patches}, notes.md and gate.log. "
                        f"Or make a directory holding patches/ from {patches}, "
                        f"{files}, "
                        f"then call job_deliver(job=\"{job['id']}\", dir=<that directory>). {FINAL_MESSAGE}",
            },
            "rounds": self.rounds(job),
        }

    def inspect(self, job_id, item=None, diff=None, file=None):
        job = self.store.load_job(str(job_id))
        if item is not None and diff:
            raise LightjobError("give item or diff, not both")
        if item is None and not diff:
            raise LightjobError("give item (an open item id such as item-2) or diff=true")
        if item is not None:
            if file is not None:
                raise LightjobError("file goes with diff=true only")
            return inspecting.inspect_item(self.store, job, _text(item, "item"))
        return inspecting.inspect_diff(job, None if file is None else _text(file, "file"))

    def gate(self, job_id, directory, full=False):
        if not isinstance(full, bool):
            raise LightjobError("full must be true or false")
        job = self._open_job(job_id)
        self._not_judging(job)
        committed = self._committed_spec(job["repo"], job["commit"], job["spec"]["rel"])
        text = committed.decode("utf-8", errors="replace")
        gate, env = judge.parse_spec(text), judge.parse_env(text)
        clone = self._clone(job, directory, "dir")
        speed = "fast" if gate.fast and not full else "full"
        commands = gate.fast if speed == "fast" else gate.commands
        if not full:
            with tempfile.TemporaryDirectory() as logs:
                rows = self._run_gate(commands, clone, gate.timeout, Path(logs), env)[0]
            self._record_clone(job["id"], clone, judge.git_probe(["rev-parse", "HEAD"], clone))
            return {"gate": speed, "commands": rows}
        head = judge.git(["rev-parse", "HEAD"], cwd=clone).stdout.strip()
        dirty = {"dirty": True} if dirty_files(clone) else {}
        started = now()
        folder = self._gate_folder(job["id"])
        rows, results = self._run_gate(commands, clone, gate.timeout, folder, env)
        write_json(folder / "run.json", {
            "clone": str(clone), "head": head, "time": started, **dirty,
            "commands": [{"command": r["command"], "exit_code": r["exit_code"], "seconds": r["seconds"],
                          "log": r["log"]} for r in results]})
        self._record_clone(job["id"], clone, head)
        answer = {"gate": speed, "commands": rows, **dirty}
        preflight = self._preflight(job, gate, clone, head)
        if preflight is not None:
            answer["preflight"] = preflight
        return answer

    @staticmethod
    def _preflight(job, gate, clone, head):
        if head == job["commit"]:
            return None
        names = judge.git(["--no-optional-locks", "diff", "--name-only", "--no-renames", "-z",
                           job["commit"], "HEAD"], cwd=clone).stdout
        outside = judge.outside_scope([p for p in names.split("\0") if p], gate.scope)
        diff = judge.delivery_diff(clone, job["commit"])
        shortcuts = judge.shortcut_hits(diff)
        comments = [] if gate.comments_allowed else judge.comment_hits(diff)
        over_diff = None
        if gate.max_diff is not None:
            stats = judge.diff_stats(diff)
            if stats["total"] > gate.max_diff:
                over_diff = {**stats, "max": gate.max_diff}
        if not outside and not shortcuts and not comments and over_diff is None:
            return None
        result = {"outside": outside, "shortcuts": shortcuts, "comments": comments}
        if over_diff is not None:
            result["diff"] = over_diff
        return result

    def _record_clone(self, job_id, clone, head):
        write_atomic(self.store.job_dir(job_id) / "clone.json",
                     json.dumps({"path": str(clone), "head": head, "recorded": now()}).encode("utf-8"))

    @staticmethod
    def _run_gate(commands, clone, timeout, logs, env):
        rows, results = [], []
        for number, command in enumerate(commands):
            result = judge.run_gate_command(command, clone, timeout, logs / f"{number}.log", env)
            row = [result["exit_code"], result["seconds"]]
            if result["exit_code"] != 0:
                lines = Path(result["log"]).read_text(encoding="utf-8", errors="replace").splitlines()
                row.append("\n".join(lines[-GATE_TAIL:]))
            rows.append(row)
            results.append(result)
        return rows, results

    def _gate_folder(self, job_id):
        with self.store.lock():
            root = self.store.job_dir(job_id) / "gates"
            names = [int(p.name) for p in root.iterdir() if p.name.isdigit()] if root.is_dir() else []
            folder = root / str(1 + max(names, default=0))
            folder.mkdir(parents=True, exist_ok=True)
            return folder

    @staticmethod
    def _clone(job, directory, name):
        clone = Path(_text(directory, name)).resolve()
        known = judge.is_clone(clone) and judge.git(["cat-file", "-e", job["commit"] + "^{commit}"], cwd=clone,
                                                    check=False).returncode == 0
        if not known:
            raise LightjobError(f"{name} {clone} is not a git clone of the job's repository {job['repo']}; "
                                "give the path of your clone")
        return clone

    @staticmethod
    def question_rows(job):
        return [{"id": q["id"], "text": q["text"], "asked": q["asked"],
                 "answer": "open" if q["answer"] is None else q["answer"]["text"]} for q in job.get("questions", [])]

    def version_rows(self, job):
        return [{"n": n, "commit": v["commit"], "pinned": v["pinned"], "sha256": v["sha256"]}
                for n, v in enumerate(self.versions(job), start=1)]

    @staticmethod
    def rounds(job):
        rounds = []
        for delivery in job["deliveries"]:
            verdict = next((v for v in job["verdicts"] if v["delivery"] == delivery["n"]), None)
            answers = verdict["answers"] if verdict else []
            rounds.append({
                "delivery": delivery["n"],
                "sha256": delivery["sha256"],
                "delivered": delivery["delivered"],
                "verdict": None if verdict is None else ("pass" if verdict["pass"] else "fail"),
                "reason": verdict["reason"] if verdict else None,
                "accepted": [a for a in answers if a["accept"]],
                "rejected": [a for a in answers if not a["accept"]],
            })
        return rounds

    def status(self, job_id=None):
        if job_id is None:
            loaded, broken = self.load_jobs()
            return {"jobs": [self.summary(job) for _, job in loaded], **broken}
        job = self.store.load_job(str(job_id))
        reports = []
        for delivery in job["deliveries"]:
            path = self.store.report_path(job["id"], delivery["n"])
            if path.is_file():
                reports.append(read_json(path))
        fails = [v for v in job["verdicts"] if not v["pass"]]
        closed = job.get("closed")
        running = self.judging(job)
        extra = {} if running is None else {"judging": running}
        return {**self.summary(job), **extra, "job": job, "reports": reports,
                "questions": self.question_rows(job), "versions": self.version_rows(job),
                "merges": job.get("merges", []), "notes": self.notes(job),
                "last_fail_reason": fails[-1]["reason"] if fails else None,
                "closed_reason": None if closed is None else closed["reason"]}

    def resume(self, job_id=None, repo=None):
        if job_id is not None and repo is not None:
            raise LightjobError("give job or repo, not both")
        if job_id is None:
            jobs = []
            loaded, broken = self.load_jobs()
            for _, job in loaded:
                if repo is not None and not same_path(job["repo"], repo):
                    continue
                state = self.state(job)
                paused = state == "closed" and job["closed"].get("paused") is True
                if (state == "closed" and not paused) or (state == "paid" and not job.get("merge_due", False)):
                    continue
                row = {"id": job["id"], "title": cut(job["title"], TITLE_CUT), "state": state,
                       "repo": job["repo"], "next": self.next_action(job, state),
                       "notes": len(self.notes(job))}
                record = self.clone_record(job["id"])
                if record is not None and not Path(record["path"]).exists():
                    row["clone_missing"] = True
                jobs.append(row)
            return {"jobs": jobs, "drafts": self.drafts(repo), **broken}
        job = self.store.load_job(str(job_id))
        state = self.state(job)
        versions = self.versions(job)
        fails = [v for v in job["verdicts"] if not v["pass"]]
        closed = job.get("closed")
        items, more = self.resume_items(job, state)
        notes, more_notes = self.resume_notes(job)
        clone = self.resume_clone(job, state)
        following = self.next_action(job, state)
        if following["tool"] in ("job_brief", "job_deliver") and clone is not None and (clone["undelivered"] or 0) > 0:
            following["why"] += (f"; the clone {clone['path']} holds {clone['undelivered']} undelivered commits: "
                                 "run job_gate with full=true there, then job_deliver")
        answer = {
            "job": job["id"], "title": cut(job["title"], TITLE_CUT), "state": state, "repo": job["repo"],
            "spec": {"rel": versions[-1]["rel"], "version": len(versions), "commit": versions[-1]["commit"]},
            "state_dir": str(self.store.root), "rounds": len(job["deliveries"]),
            "next": following, "clone": clone,
            "open_questions": [{"id": q["id"], "text": cut(q["text"], QUESTION_CUT)}
                               for q in job.get("questions", []) if q["answer"] is None],
            "open_items": items,
            "last_fail_reason": cut(fails[-1]["reason"], REASON_CUT) if fails else None,
            "closed_reason": None if closed is None else cut(closed["reason"], REASON_CUT),
            "judging": self.resume_judging(job),
            "notes": notes, "notes_rule": NOTES_RULE,
        }
        if more:
            answer["more_items"] = more
        if more_notes:
            answer["more_notes"] = more_notes
        return answer

    def resume_judging(self, job):
        if not job["deliveries"]:
            return None
        n = job["deliveries"][-1]["n"]
        outcome, status = self._judging(job, n)
        if outcome == "running":
            return {"delivery": n, "seconds": round(time.time() - status.get("started", 0), 1)}
        if outcome == "failed":
            return {"delivery": n, "failed": True}
        return None

    def resume_items(self, job, state):
        if state != "judged":
            return [], 0
        report = read_json(self.store.report_path(job["id"], job["deliveries"][-1]["n"]))
        items = [{"id": i["id"], "kind": i["kind"], "refs": i.get("refs", [])[:REF_LIMIT],
                  "text": cut(i["text"], ITEM_CUT)} for i in report["open_items"][:ITEM_LIMIT]]
        return items, max(0, len(report["open_items"]) - ITEM_LIMIT)

    def clone_record(self, job_id):
        try:
            record = read_json(self.store.job_dir(job_id) / "clone.json")
        except (OSError, ValueError):
            return None
        if not isinstance(record, dict) or not isinstance(record.get("path"), str):
            return None
        return record

    def resume_clone(self, job, state):
        record = self.clone_record(job["id"])
        if record is None:
            return None
        path = record["path"]
        exists = Path(path).is_dir() and (Path(path) / ".git").exists()
        dirty = undelivered = None
        if exists:
            status = judge.git_probe(["status", "--porcelain", "--untracked-files=no"], path)
            dirty = None if status is None else bool(status)
            delivered = job["deliveries"][-1].get("head") if job["deliveries"] else None
            count = judge.git_probe(["rev-list", "--count", f"{delivered or job['commit']}..HEAD"], path)
            undelivered = int(count) if count is not None and count.isdigit() else None
        warnings = []
        if not exists:
            warnings.append(f"clone missing: {path}")
        if dirty:
            warnings.append(f"uncommitted changes in {path}")
        if undelivered and state in ("open", "failed"):
            warnings.append(f"{undelivered} commits not delivered in {path}")
        temporary = self.in_temp_root(path)
        if temporary and state not in ("paid", "closed"):
            warnings.append(f"clone in a temporary folder: {path}")
        return {"path": path, "exists": exists, "dirty": dirty, "undelivered": undelivered,
                "temporary": temporary, "warnings": warnings}

    def in_temp_root(self, path):
        def norm(value):
            return os.path.normcase(str(Path(value).resolve()))

        root = norm(self.temp_root)
        try:
            return os.path.commonpath([norm(path), root]) == root
        except ValueError:
            return False

    def next_action(self, job, state):
        def step(tool, who, why):
            return {"tool": tool, "who": who, "why": why}

        deliveries = job["deliveries"]
        n = deliveries[-1]["n"] if deliveries else None
        if state == "closed" and job["closed"].get("paused") is True:
            return step("job_reopen", "poster", f"paused: {cut(job['closed']['reason'], REASON_CUT)}")
        if state == "closed":
            return step(None, None, f"the job is closed: {cut(job['closed']['reason'], REASON_CUT)}")
        if state == "paid" and job.get("merge_due", False):
            return step("job_merge", "poster", f"the job is paid and delivery {n} is not merged yet")
        if state == "paid":
            return step(None, None, f"the job is paid for delivery {n}")
        open_ids = self.open_questions(job)
        if open_ids:
            return step("job_answer", "poster", f"questions {', '.join(open_ids)} wait for an answer")
        outcome = None if n is None else self._judging(job, n)
        if outcome is not None and outcome[0] == "running":
            seconds = round(time.time() - outcome[1].get("started", 0), 1)
            return step("job_judge", "poster", f"delivery {n} is being judged, for {seconds} s")
        if outcome is not None and outcome[0] == "failed":
            return step("job_judge", "poster",
                        f"the judging of delivery {n} failed and is reported; a new judging starts")
        if state == "open":
            return step("job_brief", "worker",
                        "read the brief, work in a clone, run job_gate, then job_deliver")
        if state == "delivered":
            return step("job_judge", "poster", f"delivery {n} has no report yet; judge it")
        if state == "judged":
            count = len(read_json(self.store.report_path(job["id"], n))["open_items"])
            return step("job_verdict", "poster",
                        f"delivery {n} is judged; {count} open items need an answer, then record the verdict")
        if state == "failed":
            limit = self._max_rounds(job)
            if limit is not None and len(deliveries) >= limit:
                return step("job_close", "poster",
                            f"reached max-rounds ({limit}) after {len(deliveries)} failed round(s); escalate to poster")
            return step("job_deliver", "worker", f"round {len(deliveries) + 1} answers the last fail reason")
        return step("job_pay", "poster", f"delivery {n} passed; pay it")

    def summary(self, job):
        return {"id": job["id"], "title": job["title"], "state": self.state(job),
                "rounds": len(job["deliveries"]), "bounty": job["bounty"]}

    def state(self, job):
        if job["payment"] is not None:
            return "paid"
        if job.get("closed") is not None:
            return "closed"
        if not job["deliveries"]:
            return "open"
        n = job["deliveries"][-1]["n"]
        for verdict in job["verdicts"]:
            if verdict["delivery"] == n:
                return "passed" if verdict["pass"] else "failed"
        if self.store.report_path(job["id"], n).is_file():
            return "judged"
        return "delivered"

    @staticmethod
    def _latest_delivery(job):
        if not job["deliveries"]:
            raise LightjobError(f"job {job['id']} has no delivery yet; a worker delivers with job_deliver")
        return job["deliveries"][-1]
