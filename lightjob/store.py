import hashlib
import json
import os
import re
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

REPLACE_SECONDS = 2.0
LOCK_STALE_SECONDS = 60
LOCK_TIMEOUT_SECONDS = 30.0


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


def replace_with_retry(source, target, replace, seconds):
    deadline = time.monotonic() + seconds
    delay = 0.01
    while True:
        try:
            replace(source, target)
            return
        except PermissionError:
            left = deadline - time.monotonic()
            if left <= 0:
                raise
            time.sleep(min(delay, left))
            delay = min(delay * 2, 0.2)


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
        if not path.is_file():
            raise LightjobError(
                f"job {job_id} does not exist under {self.root}; call job_status with no job to list jobs"
            )
        return read_json(path)

    def save_job(self, job):
        write_json(self.job_dir(job["id"]) / "job.json", job)

    def report_path(self, job_id, n):
        return self.job_dir(job_id) / "reports" / f"{n}.json"

    def load_ledger(self):
        if not self.ledger_path.is_file():
            return {"payments": []}
        return read_json(self.ledger_path)

    def save_ledger(self, ledger):
        write_json(self.ledger_path, ledger)

    @contextmanager
    def lock(self, name="state", timeout=LOCK_TIMEOUT_SECONDS, stale=LOCK_STALE_SECONDS):
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / f".{name}.lock"
        deadline = time.monotonic() + timeout
        delay = 0.01
        while True:
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.close(fd)
                break
            except FileExistsError:
                try:
                    age = time.time() - path.stat().st_mtime
                except FileNotFoundError:
                    continue
                if age > stale:
                    try:
                        path.unlink()
                    except FileNotFoundError:
                        pass
                    continue
                left = deadline - time.monotonic()
                if left <= 0:
                    raise LightjobError(f"timed out waiting for lock {path}") from None
                time.sleep(min(delay, left))
                delay = min(delay * 2, 0.2)
        try:
            yield
        finally:
            path.unlink(missing_ok=True)
