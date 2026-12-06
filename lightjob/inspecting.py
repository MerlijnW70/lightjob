import re
from pathlib import Path

from . import judge
from .store import LightjobError, read_json

DIFF_LIMIT = 64 * 1024
SIGNATURE = re.compile(r"\n-- \n[^\n]*\n\n?\Z")
HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
DIFF_LINE = re.compile(r"^diff --git a/(.+) b/(.+)$")


def latest_report(store, job):
    for delivery in reversed(job["deliveries"]):
        path = store.report_path(job["id"], delivery["n"])
        if path.is_file():
            return read_json(path), delivery
    raise LightjobError(f"job {job['id']} has no report yet; the poster judges a delivery with job_judge")


def inspect_item(store, job, item_id):
    report, delivery = latest_report(store, job)
    items = report["open_items"]
    found = next((i for i in items if i["id"] == item_id), None)
    if found is None:
        known = ", ".join(i["id"] for i in items) or "none"
        raise LightjobError(f"job {job['id']} has no item {item_id!r} in its latest report; its items are {known}")
    answer = {"job": job["id"], "delivery": report["delivery"], "id": found["id"], "kind": found["kind"],
              "file": found["file"], "line": found.get("line"), "text": found["text"]}
    if found["kind"] == "deviation":
        deviations = [i["id"] for i in items if i["kind"] == "deviation"]
        notes = Path(delivery["files"]) / "notes.md"
        lines = judge.deviation_lines(notes.read_text(encoding="utf-8", errors="replace")) if notes.is_file() else []
        index = deviations.index(found["id"])
        answer["deviation"] = lines[index] if index < len(lines) else found["text"]
    return answer


def split_sections(text):
    text = SIGNATURE.sub("\n", text, count=1)
    parts = re.split(r"(?m)^(?=diff --git )", text)
    sections = []
    for part in parts[1:]:
        first = part.split("\n", 1)[0]
        match = DIFF_LINE.match(first)
        sections.append((match.group(2), part))
    return sections


def count_lines(section):
    added = removed = 0
    old = new = 0
    for line in section.split("\n")[1:]:
        if old <= 0 and new <= 0:
            hunk = HUNK.match(line)
            if hunk:
                old = int(hunk.group(1) if hunk.group(1) is not None else 1)
                new = int(hunk.group(2) if hunk.group(2) is not None else 1)
            continue
        if line.startswith("+"):
            added += 1
            new -= 1
        elif line.startswith("-"):
            removed += 1
            old -= 1
        elif line.startswith(" "):
            old -= 1
            new -= 1
    return added, removed


def cut(text):
    size = len(text.encode("utf-8"))
    if size <= DIFF_LIMIT:
        return text, size, False
    kept = []
    used = 0
    for line in text.splitlines(keepends=True):
        used += len(line.encode("utf-8"))
        if used > DIFF_LIMIT:
            break
        kept.append(line)
    return "".join(kept), size, True


def inspect_diff(job, file=None):
    if not job["deliveries"]:
        raise LightjobError(f"job {job['id']} has no delivery yet; a worker delivers with job_deliver")
    delivery = job["deliveries"][-1]
    patches = sorted((Path(delivery["files"]) / "patches").glob("*.patch"))
    texts = [p.read_text(encoding="utf-8", errors="replace") for p in patches]
    totals = {}
    pieces = []
    for text in texts:
        sections = split_sections(text)
        for path, section in sections:
            added, removed = count_lines(section)
            count = totals.setdefault(path, [0, 0])
            count[0] += added
            count[1] += removed
            if path == file:
                pieces.append(section)
        if file is None:
            pieces.append(text)
    if file is not None and file not in totals:
        raise LightjobError(f"delivery {delivery['n']} of job {job['id']} does not change {file!r}; "
                            f"it changes {', '.join(totals) or 'nothing'}")
    shown, size, truncated = cut("".join(pieces))
    answer = {"job": job["id"], "delivery": delivery["n"], "diff": shown,
              "files": [{"file": p, "added": a, "removed": r} for p, (a, r) in totals.items()]}
    if truncated:
        answer["truncated"] = True
        answer["bytes"] = size
    return answer
