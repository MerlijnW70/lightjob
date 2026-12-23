import hashlib
import json
import os
import re
import secrets
import tempfile
import time
from contextlib import contextmanager, suppress
from pathlib import Path

REPLACE_SECONDS = 2.0
LOCK_STALE_SECONDS = 60
LOCK_TIMEOUT_SECONDS = 75


class LightjobError(Exception):
    pass


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def retry_denied(action, seconds=REPLACE_SECONDS):
    deadline = time.monotonic() + seconds
    delay = 0.01
    while True:
        try:
            return action()
        except PermissionError:
            left = deadline - time.monotonic()
            if left <= 0:
                raise
            time.sleep(min(delay, left))
            delay = min(delay * 2, 0.2)


def replace_with_retry(source, target, replace=os.replace, seconds=REPLACE_SECONDS):
    retry_denied(lambda: replace(source, target), seconds)


def write_atomic(path, data, replace=os.replace, seconds=REPLACE_SECONDS):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        replace_with_retry(tmp, path, replace, seconds)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def write_json(path, value):
    write_atomic(path, (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("utf-8"))


def read_json(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def claim(path, token):
    fd = retry_denied(lambda: os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    with os.fdopen(fd, "wb") as handle:
        handle.write(token)


def read_bytes(path):
    with open(path, "rb") as handle:
        return handle.read()


def remove(path):
    with suppress(FileNotFoundError):
        retry_denied(lambda: os.unlink(path))


def release(path, token):
    with suppress(FileNotFoundError):
        if retry_denied(lambda: read_bytes(path)) == token:
            remove(path)


def older(path, seconds):
    try:
        return time.time() - os.stat(path).st_mtime > seconds
    except OSError:
        return False


def break_stale(path, stale):
    guard, token = path.with_name(f"{path.name}.break"), secrets.token_hex().encode("ascii")
    try:
        claim(guard, token)
    except FileExistsError:
        if older(guard, stale):
            remove(guard)
        return False
    try:
        old = older(path, stale)
        if old:
            remove(path)
        return old
    finally:
        release(guard, token)


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.jobs = self.root / "jobs"
        self.ledger_path = self.root / "ledger.json"

    def job_dir(self, job_id):
        if not isinstance(job_id, str) or not re.fullmatch(r"[1-9][0-9]*", job_id):
            raise LightjobError(
                f"job id {job_id!r} is not valid; job ids are positive integers such as '1' "
                "(call job_status with no job to list them)"
            )
        return self.jobs / job_id

    def job_ids(self):
        if not self.jobs.is_dir():
            return []
        ids = [p.name for p in self.jobs.iterdir() if p.name.isdigit() and (p / "job.json").is_file()]
        return sorted(ids, key=int)

    def new_job_id(self):
        ids = self.job_ids()
        return str(int(ids[-1]) + 1 if ids else 1)

    def load_job(self, job_id):
        path = self.job_dir(job_id) / "job.json"
        try:
            return retry_denied(lambda: read_json(path))
        except FileNotFoundError:
            raise LightjobError(
                f"job {job_id} does not exist under {self.root}; call job_status with no job to list jobs"
            ) from None

    def save_job(self, job):
        write_json(self.job_dir(job["id"]) / "job.json", job)

    def report_path(self, job_id, n):
        return self.job_dir(job_id) / "reports" / f"{n}.json"

    def load_ledger(self):
        try:
            return retry_denied(lambda: read_json(self.ledger_path))
        except FileNotFoundError:
            return {"payments": []}

    def save_ledger(self, ledger):
        write_json(self.ledger_path, ledger)

    @contextmanager
    def lock(self, name="state", timeout=LOCK_TIMEOUT_SECONDS, stale=LOCK_STALE_SECONDS):
        self.root.mkdir(parents=True, exist_ok=True)
        path, token = self.root / f".{name}.lock", secrets.token_hex().encode("ascii")
        deadline = time.monotonic() + timeout
        delay = 0.01
        while True:
            try:
                claim(path, token)
                break
            except FileExistsError:
                if older(path, stale) and break_stale(path, stale):
                    continue
                left = deadline - time.monotonic()
                if left <= 0:
                    raise LightjobError(f"timed out waiting for lock {path}") from None
                time.sleep(min(delay, left))
                delay = min(delay * 2, 0.2)
        try:
            yield
        finally:
            release(path, token)
