import re
from pathlib import Path

from . import judge
from .store import LightjobError, read_json, sha256_file

DIFF_LIMIT = 64 * 1024
SIGNATURE = re.compile(r"\n-- \n[^\n]*\n\n?\Z")
HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
DIFF_LINE = re.compile(r"^diff --git a/(.+) b/(.+)$")
QUOTED_DEST = re.compile(r'^diff --git (?:a/.+|"(?:[^"\\]|\\.)*") ("(?:[^"\\]|\\.)*")$')
QUOTED_SRC = re.compile(r'^diff --git "(?:[^"\\]|\\.)*" b/(.+)$')
C_ESCAPE = re.compile(rb'\\([0-7]{3}|[abfnrtv\\"])')
C_ESCAPES = {b"a": b"\a", b"b": b"\b", b"f": b"\f", b"n": b"\n", b"r": b"\r", b"t": b"\t", b"v": b"\v",
             b"\\": b"\\", b'"': b'"'}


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


def unquote_path(token):
    if len(token) >= 2 and token[0] == '"' and token[-1] == '"':
        raw = C_ESCAPE.sub(lambda m: bytes([int(m.group(1), 8)]) if m.group(1)[:1] in b"01234567"
                           else C_ESCAPES[m.group(1)], token[1:-1].encode("utf-8"))
        return raw.decode("utf-8", errors="replace")
    return token


def strip_side(token, prefix):
    path = unquote_path(token)
    return path[len(prefix):] if path.startswith(prefix) else ""


def section_path(part):
    lines = part.split("\n")
    first = lines[0]
    quoted = QUOTED_DEST.match(first)
    if quoted:
        path = strip_side(quoted.group(1), "b/")
        if path:
            return path
    elif (src_quoted := QUOTED_SRC.match(first)):
        return src_quoted.group(1)
    elif first.count(" b/") == 1 and (match := DIFF_LINE.match(first)):
        return match.group(2)
    fallback = ""
    for line in lines[1:]:
        if line.startswith("@@"):
            break
        if line.startswith("+++ "):
            path = strip_side(line[4:].rstrip("\t"), "b/")
            if path:
                return path
        elif line.startswith("--- "):
            fallback = strip_side(line[4:].rstrip("\t"), "a/")
    return fallback


def split_sections(text):
    text = SIGNATURE.sub("\n", text, count=1)
    parts = re.split(r"(?m)^(?=diff --git )", text)
    sections = []
    for part in parts[1:]:
        path = section_path(part)
        if path:
            sections.append((path, part))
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
    found = sha256_file(delivery["tar"]) if Path(delivery["tar"]).is_file() else "missing"
    if found != delivery["sha256"]:
        raise LightjobError(f"delivery {delivery['n']} of job {job['id']} was altered: its tar hashes to {found}, "
                            f"recorded {delivery['sha256']}")
    texts = [data.decode("utf-8", errors="replace").replace("\r\n", "\n")
             for _, data in judge.delivered_patches(delivery["tar"])]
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
