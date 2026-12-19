import re
import tarfile

UNITS = ("ms", "s", "%", "KiB", "KB", "MiB", "MB", "GiB", "GB", "x", "fps", "tests", "files", "frames")
MEASURED = re.compile(
    r"(?<![\w.])(\d+(?:\.\d+)?)[ ]?(" + "|".join(sorted(map(re.escape, UNITS), key=len, reverse=True)) + r")(?![A-Za-z0-9_])"
)
NUMBER = re.compile(r"\d+(?:\.\d+)?")
HEADING = re.compile(r"\s{0,3}#{1,6}(\s|$)")
FENCE = re.compile(r"\s{0,3}(`{3,}|~{3,})")
INLINE_CODE = re.compile(r"`[^`\n]+`")
HEX_WORD = re.compile(r"\b[0-9a-f]{7,40}\b")


def mask_commits(line):
    def blank(match):
        word = match.group(0)
        if re.search(r"[a-f]", word) or len(word) == 40:
            return " " * len(word)
        return word

    return HEX_WORD.sub(blank, line)


def measured_numbers(notes):
    found = []
    fence = None
    for index, line in enumerate(notes.replace("\r\n", "\n").split("\n"), start=1):
        marker = FENCE.match(line)
        if fence is not None:
            if marker and marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence) and not line.strip(" `~"):
                fence = None
            continue
        if marker:
            fence = marker.group(1)
            continue
        if HEADING.match(line):
            continue
        seen = set()
        for match in MEASURED.finditer(mask_commits(INLINE_CODE.sub(" ", line))):
            key = (match.group(1), match.group(2))
            if key not in seen:
                seen.add(key)
                found.append((index, key[0], key[1], line.strip()))
    return found


def read_delivered_log(tar_path):
    with tarfile.open(tar_path) as tar:
        members = sorted((m for m in tar.getmembers() if m.isfile() and m.name.endswith(".log")),
                         key=lambda m: m.name.replace("\\", "/"))
        return "".join(tar.extractfile(m).read().decode("utf-8", errors="replace") for m in members)


def read_judge_logs(log_root):
    texts = []
    for pattern in ("gate-*.log", "repeat-*.log"):
        for path in sorted(log_root.glob(pattern)):
            texts.append(path.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(texts)


def number_items(notes, *logs):
    backed = set()
    for text in logs:
        backed.update(NUMBER.findall(text))
    return [
        {"kind": "number", "file": "notes.md", "line": line, "text": f"{number} {unit}: {text}"}
        for line, number, unit, text in measured_numbers(notes)
        if number not in backed
    ]
