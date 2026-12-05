"""State on disk: plain JSON files under one directory, written atomically."""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path


class LightjobError(Exception):
    """An error reported to the caller as an MCP tool result with isError true."""


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def write_atomic(path, data):
    """Write bytes to a temporary file next to path, then rename it over path."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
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
    """Paths and records under the state directory."""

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
