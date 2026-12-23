import argparse
import base64
import json
import os
import queue
import sys
import threading
import traceback
from pathlib import Path

from . import __version__, judge
from .jobs import JudgingExists, Lightjob, cut
from .store import LightjobError

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

JOB = {"type": "string", "description": "Job id, as job_post returned it."}

TOOLS = [
    {
        "name": "job_post",
        "description": "Post a job: pin a spec file inside a git repository at a commit, with a bounty.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "spec": {"type": "string", "description": "Spec markdown file, absolute or relative to repo."},
                "repo": {"type": "string", "description": "Path of the git working tree."},
                "commit": {"type": "string", "description": "Commit sha or ref to pin."},
                "bounty": {"type": "number", "description": "Amount paid in the ledger on a pass, positive and finite."},
                "title": {"type": "string", "description": "Short title of the job."},
                "holdout": {"type": "array", "items": {"type": "string"},
                            "description": "Optional hidden validation commands run only during job_judge (never shown in job_brief or run by job_gate)."},
            },
            "required": ["spec", "repo", "commit", "bounty", "title"],
            "additionalProperties": False,
        },
    },
    {
        "name": "job_lint",
        "description": "Warn about a spec before posting it: what job_post would refuse, vague requirement words, "
                       "references to undefined items, tests of the scope no gate command runs, pinned (a spec name "
                       "a test compares to a literal) and enumeration (a new name beside a test listing its "
                       "siblings) and option (a gate option written without its colon). Reads the spec on disk and the repository at the commit; changes nothing.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "spec": {"type": "string", "description": "Spec markdown file, absolute or relative to repo."},
                "repo": {"type": "string", "description": "Path of the git working tree."},
                "commit": {"type": "string", "description": "Commit sha or ref to read the repository at."},
            },
            "required": ["spec", "repo", "commit"],
            "additionalProperties": False,
        },
    },
    {
        "name": "job_deliver",
        "description": "Deliver a round: from your clone with notes (lightjob writes patches/, notes.md and "
                       "gate.log), or a directory with patches/ (git format-patch output), notes.md and logs. "
                       "Refused once the job is merged, and for a clone with a merge commit after the base commit.",
        "inputSchema": {
            "type": "object",
            "properties": {"job": JOB, "dir": {"type": "string", "description": "The delivery directory."},
                           "clone": {"type": "string", "description": "Your clone, its work committed and "
                                     "job_gate with full=true run at its HEAD without uncommitted changes; give "
                                     "notes with it."},
                           "notes": {"type": "string", "description": "With clone: the text of notes.md, with a "
                                     "## Deviations section."},
                           "evidence": {"type": "string", "description": "With clone: optional directory whose "
                                        "contents are packed under evidence/."}},
            "required": ["job"],
            "additionalProperties": False,
        },
    },
    {
        "name": "job_judge",
        "description": "Judge the latest delivery in the background: apply, scope, gate, shortcut and comment scan "
                       "and deviations. Waits up to wait seconds for the report; if it has not come, answers state "
                       "judging, and a later call waits again.",
        "inputSchema": {
            "type": "object",
            "properties": {"job": JOB,
                           "wait": {"type": "integer", "minimum": 0, "maximum": 110,
                                    "description": "Seconds to wait for the report (default 90)."}},
            "required": ["job"],
            "additionalProperties": False,
        },
    },
    {
        "name": "job_verdict",
        "description": "Record a pass or fail for the latest delivery, answering every open item. Give delivery, the "
                       "round you judged; without it a verdict is refused while the latest delivery has no report "
                       "and an earlier one has a report but no verdict.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job": JOB,
                "delivery": {"type": "integer",
                             "description": "Number of the delivery you judged; refused when it is not the latest."},
                "pass": {"type": "boolean"},
                "reason": {"type": "string", "description": "Required for a fail; shown to the worker."},
                "answers": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "accept": {"type": "boolean"},
                            "why": {"type": "string"},
                        },
                        "required": ["id", "accept", "why"],
                    },
                },
            },
            "required": ["job", "pass"],
            "additionalProperties": False,
        },
    },
    {
        "name": "job_pay",
        "description": "Write a payment to the ledger for a job whose latest delivery passed.",
        "inputSchema": {
            "type": "object",
            "properties": {"job": JOB},
            "required": ["job"],
            "additionalProperties": False,
        },
    },
    {
        "name": "job_brief",
        "description": "The exact work and rules of a job: requirements, edge cases, examples, scope, gate, "
                       "rules, delivery instructions and earlier rounds.",
        "inputSchema": {
            "type": "object",
            "properties": {"job": JOB},
            "required": ["job"],
            "additionalProperties": False,
        },
    },
    {
        "name": "job_inspect",
        "description": "Read the whole of one open item of the job's latest report (item), or the unified diff of "
                       "the latest delivery with the lines added and removed per file (diff, optionally limited to "
                       "one file); give exactly one of item and diff.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job": JOB,
                "item": {"type": "string", "description": "Open item id, such as item-2."},
                "diff": {"type": "boolean", "description": "true: the delivery's diff."},
                "file": {"type": "string", "description": "With diff: only this path."},
            },
            "required": ["job"],
            "additionalProperties": False,
        },
    },
    {
        "name": "job_gate",
        "description": "Run the job's gate in your clone: the fast gate when the spec has fast lines, else the full "
                       "gate; full=true always runs the full gate. Per command the exit code and seconds, and the "
                       "last 30 output lines of a failing command. With full=true also dirty when a tracked file "
                       "has uncommitted changes, and such a run backs no delivery, and preflight with the lines the "
                       "judge will flag.",
        "inputSchema": {
            "type": "object",
            "properties": {"job": JOB, "dir": {"type": "string", "description": "Your clone of the job's repository."},
                           "full": {"type": "boolean", "description": "Run the full gate even when fast lines exist."}},
            "required": ["job", "dir"],
            "additionalProperties": False,
        },
    },
    {
        "name": "job_close",
        "description": "Close a job that is not paid, or a paid job whose merge is due and will not be done, with a "
                       "reason; a closed job takes no delivery, judging, verdict, payment, merge or gate run. A paid "
                       "job stays paid, job_resume no longer lists it and job_prune leaves its clone alone. With "
                       "paused true, only for a job that is not paid, the close can be undone by job_reopen.",
        "inputSchema": {
            "type": "object",
            "properties": {"job": JOB, "reason": {"type": "string", "description": "Why the job is closed."},
                           "paused": {"type": "boolean", "description": "Close the job as paused so job_reopen can "
                                                                         "take it up again."}},
            "required": ["job", "reason"],
            "additionalProperties": False,
        },
    },
    {
        "name": "job_reopen",
        "description": "Reopen a job that was closed with paused true; it returns to the state it had before it "
                       "was closed.",
        "inputSchema": {
            "type": "object",
            "properties": {"job": JOB},
            "required": ["job"],
            "additionalProperties": False,
        },
    },
    {
        "name": "job_question",
        "description": "Ask the poster a question about a job that is neither closed nor paid; a pass waits until "
                       "every question is answered.",
        "inputSchema": {
            "type": "object",
            "properties": {"job": JOB, "text": {"type": "string", "description": "The question."}},
            "required": ["job", "text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "job_note",
        "description": "Keep a decision or remark beside a job, of any state; notes are context only and the spec "
                       "decides. job_resume lists the newest five.",
        "inputSchema": {
            "type": "object",
            "properties": {"job": JOB, "text": {"type": "string", "description": "The note, 1 to 1000 characters."}},
            "required": ["job", "text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "job_answer",
        "description": "Answer a question of a job; with spec and commit together, pin a new spec version that "
                       "later deliveries are judged against.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job": JOB,
                "question": {"type": "string", "description": "Question id, such as q1."},
                "text": {"type": "string", "description": "The answer."},
                "spec": {"type": "string", "description": "Spec markdown file of the new version."},
                "commit": {"type": "string", "description": "Commit sha or ref of the new version."},
            },
            "required": ["job", "question", "text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "job_merge",
        "description": "Merge a job whose latest delivery passed: clone the repository at its HEAD, apply the "
                       "delivery's patches, run the merge commands there, and only if all pass apply the same "
                       "patches to the repository itself; any failure leaves the repository as it was.",
        "inputSchema": {
            "type": "object",
            "properties": {"job": JOB},
            "required": ["job"],
            "additionalProperties": False,
        },
    },
    {
        "name": "job_resume",
        "description": "The next action from stored state: with job, its state, open questions and items and who "
                       "calls which tool next; without job, every unfinished job, paused jobs included, with its next "
                       "action, and the drafts linted but not posted, optionally only those of one repo; jobs whose "
                       "file cannot be read are under broken. Changes nothing.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job": JOB,
                "repo": {"type": "string", "description": "Only jobs of this repository directory."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500,
                          "description": "Without job: newest N jobs and drafts to return (default 20)."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "job_status",
        "description": "Without job: all jobs with state, rounds and bounty, and jobs whose file cannot be read "
                       "under broken. With job: its full history.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job": JOB,
                "limit": {"type": "integer", "minimum": 1, "maximum": 500,
                          "description": "Without job: newest N jobs to return (default 20)."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "job_prune",
        "description": "Remove finished judge work/warm directories, and with clones=true also remove clean, "
                       "fully delivered worker clones of paid merged jobs. A clone that stays because it can hold "
                       "other work is under kept with the reason, a job whose file cannot be read under broken; "
                       "while a job is broken no clone is removed. With dry_run=true, report what would be removed "
                       "without deleting anything.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dry_run": {"type": "boolean", "description": "Report what would be removed without deleting anything."},
                "clones": {"type": "boolean", "description": "Also remove clean, fully delivered worker clones of paid merged jobs."},
            },
            "additionalProperties": False,
        },
    },
]

TOOL_NAMES = {tool["name"]: tool for tool in TOOLS}
TAIL_LINES = 20
WAIT_DEFAULT = 90
PRUNE_BUDGET = 60
TEXT_LIMIT = 120
STATUS_LIMIT = 20
STATUS_LIMIT_MAX = 500
RESUME_LIMIT = 20
RESUME_LIMIT_MAX = 500
STATUS_FIELDS = ("id", "title", "state", "rounds", "bounty", "judging", "last_fail_reason",
                 "closed_reason", "questions", "versions", "notes")
MERGE_FIELDS = ("attempt", "delivery", "merged", "head", "failed", "attempted")
DELIVERY_FIELDS = ("n", "sha256", "delivered", "version")
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif"}


def dumps(value):
    return json.dumps(value, separators=(",", ":"))


def compact(value):
    if isinstance(value, dict):
        pairs = [(key, compact(item)) for key, item in value.items()]
        return {key: item for key, item in pairs if item != [] and item != {}}
    if isinstance(value, list):
        return [compact(item) for item in value]
    return value


def brief_answer(brief):
    rounds = [r for r in brief["rounds"] if r["verdict"] is not None]
    return compact({**brief, "rounds": rounds})


def log_tail(path):
    lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-TAIL_LINES:])


def failed_detail(name, check):
    if name in ("gate", "holdout") and check["commands"]:
        return [[n, log_tail(c["log"])] for n, c in enumerate(check["commands"], start=1) if c["exit_code"] != 0]
    if name == "scope" and "outside" in check:
        return check["outside"]
    return check["detail"]


def judge_answer(report):
    if "state" in report:
        return report
    checks = {}
    for name, check in report["checks"].items():
        checks[name] = {"passed": check["passed"]}
        if not check["passed"]:
            checks[name]["failed"] = failed_detail(name, check)
        else:
            if check.get("skipped"):
                checks[name]["skipped"] = check["skipped"]
            if check.get("not_run"):
                checks[name]["not_run"] = check["not_run"]
    gate = [[c["exit_code"], c["seconds"]] for c in report["checks"]["gate"]["commands"]]
    items = [[i["id"], i["kind"], i["file"], i.get("line"), i["text"][:TEXT_LIMIT]] for i in report["open_items"]]
    answer = {"passed": report["passed"], "checks": checks, "gate": gate, "open_items": items}
    if "path" in report:
        answer["report"] = report["path"]
    evidence = [{"id": i["id"], "file": i["file"], "sha256": i["sha256"], "path": i["path"]}
                for i in report["open_items"] if i["kind"] == "evidence"]
    if evidence:
        answer["evidence"] = evidence
    return answer


def compact_report(report):
    extra = {k: report[k] for k in ("delivery", "judged") if k in report}
    return {**extra, **judge_answer(report)}


def status_answer(status, limit=STATUS_LIMIT):
    if "jobs" in status and "id" not in status:
        jobs = status["jobs"]
        if len(jobs) > limit:
            return {**status, "jobs": jobs[-limit:], "total": len(jobs), "more": len(jobs) - limit}
        return status
    if "id" not in status:
        return status
    out = {k: status[k] for k in STATUS_FIELDS if k in status}
    if "reports" in status:
        out["reports"] = [compact_report(r) for r in status["reports"]]
    if "merges" in status:
        out["merges"] = [{k: m[k] for k in MERGE_FIELDS if k in m} for m in status["merges"]]
    job = status.get("job")
    if isinstance(job, dict):
        for k in ("repo", "commit", "verdicts", "payment"):
            if k in job:
                out[k] = job[k]
        if isinstance(job.get("spec"), dict):
            out["spec"] = {k: job["spec"][k] for k in ("rel", "sha256") if k in job["spec"]}
        if "deliveries" in job:
            out["deliveries"] = [{k: d[k] for k in DELIVERY_FIELDS if k in d} for d in job["deliveries"]]
    return compact(out)


def resume_answer(result, limit=RESUME_LIMIT):
    if "jobs" not in result:
        return result
    jobs = result["jobs"]
    drafts = result["drafts"]
    if len(jobs) <= limit and len(drafts) <= limit:
        return result
    out = dict(result)
    if len(jobs) > limit:
        out["jobs"] = jobs[-limit:]
        out["total_jobs"] = len(jobs)
        out["more_jobs"] = len(jobs) - limit
    if len(drafts) > limit:
        out["drafts"] = drafts[-limit:]
        out["total_drafts"] = len(drafts)
        out["more_drafts"] = len(drafts) - limit
    return out


def parse_limit(args, job_id, default, maximum):
    if "limit" not in args:
        return default
    if job_id is not None:
        raise LightjobError("limit cannot be combined with job")
    limit = args["limit"]
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= maximum:
        raise LightjobError(f"limit must be an integer from 1 to {maximum}, got {limit!r}")
    return limit


def evidence_images(value):
    images = []
    for item in value.get("evidence", []):
        kind = IMAGE_TYPES.get(Path(item["file"]).suffix.lower())
        if kind is None:
            continue
        path = Path(item["path"])
        if not path.is_file():
            continue
        size = path.stat().st_size
        if size == 0 or size > judge.EVIDENCE_LIMIT:
            continue
        data = base64.b64encode(path.read_bytes()).decode("ascii")
        images.append({"type": "image", "data": data, "mimeType": kind})
    return images


def judge_tool(app, job_id, wait):
    seconds = app.wait_seconds(wait)
    if app.judge_state(job_id) == "none":
        try:
            app.judge_start(job_id)
        except JudgingExists:
            pass
    return app.judge_wait(job_id, seconds)


def call_tool(app, name, args):
    if name == "job_post":
        return app.post(args.get("spec"), args.get("repo"), args.get("commit"), args.get("bounty"), args.get("title"),
                        args.get("holdout"))
    if name == "job_lint":
        return app.lint(args.get("spec"), args.get("repo"), args.get("commit"))
    if name == "job_deliver":
        return app.deliver(args.get("job"), args.get("dir"), args.get("clone"), args.get("notes"),
                           args.get("evidence"))
    if name == "job_judge":
        return judge_answer(judge_tool(app, args.get("job"), args.get("wait", WAIT_DEFAULT)))
    if name == "job_verdict":
        return app.verdict(args.get("job"), args.get("pass"), args.get("reason"), args.get("answers"),
                           args.get("delivery"))
    if name == "job_pay":
        return app.pay(args.get("job"))
    if name == "job_gate":
        return app.gate(args.get("job"), args.get("dir"), args.get("full", False))
    if name == "job_close":
        return app.close(args.get("job"), args.get("reason"), args.get("paused", False))
    if name == "job_reopen":
        return app.reopen(args.get("job"))
    if name == "job_question":
        return app.question(args.get("job"), args.get("text"))
    if name == "job_answer":
        return app.answer(args.get("job"), args.get("question"), args.get("text"), args.get("spec"),
                          args.get("commit"))
    if name == "job_merge":
        return app.merge(args.get("job"))
    if name == "job_brief":
        return brief_answer(app.brief(args.get("job")))
    if name == "job_inspect":
        return app.inspect(args.get("job"), args.get("item"), args.get("diff"), args.get("file"))
    if name == "job_note":
        return app.note(args.get("job"), args.get("text"))
    if name == "job_resume":
        job_id = args.get("job")
        limit = parse_limit(args, job_id, RESUME_LIMIT, RESUME_LIMIT_MAX)
        return resume_answer(app.resume(job_id, args.get("repo")), limit=limit)
    if name == "job_prune":
        return app.prune(args.get("dry_run", False), args.get("clones", False), budget=PRUNE_BUDGET)
    job_id = args.get("job")
    limit = parse_limit(args, job_id, STATUS_LIMIT, STATUS_LIMIT_MAX)
    return status_answer(app.status(job_id), limit=limit)


CLEAR_TOOLS = ("job_post", "job_close", "job_pay", "job_merge")
RESUME_LINES = 15


def clear_hint(app, name, job_id):
    if name == "job_pay" and app.store.load_job(str(job_id)).get("merge_due"):
        return f"Safe to clear after job_merge {job_id}; resume with job_resume {job_id}."
    return f"Safe to clear: this job's state is saved. After /clear, resume with job_resume {job_id}."


def resume_text(app, repo):
    found = app.resume(repo=repo)
    jobs = found["jobs"]
    drafts = found["drafts"]
    if found.get("broken") or (not jobs and not drafts):
        return ""
    lines = []
    for row in jobs:
        following = row["next"]
        tool = following["tool"] or "nothing"
        who = following["who"] or "-"
        line = (f"job {row['id']} [{row['state']}] {cut(row['title'], 60)} -> {tool} ({who}): "
                f"{cut(following['why'], 100)}")
        lines.append(line + (" CLONE MISSING" if row.get("clone_missing") is True else ""))
    for draft in drafts:
        line = (f"draft {draft['rel']} in {draft['repo']} (linted {draft['linted']}, "
                f"{draft['warnings']} warnings, not posted)")
        lines.append(line + (" MISSING" if draft.get("missing") is True else ""))
    head = (f"lightjob: {len(jobs)} unfinished jobs, {len(drafts)} drafts (state {app.store.root}). "
            "Resume one with job_resume <id>.")
    shown = lines[:RESUME_LINES]
    if len(lines) > RESUME_LINES:
        shown.append(f"... and {len(lines) - RESUME_LINES} more: call job_resume")
    return "\n".join([head] + shown) + "\n"


def print_resume(root, repo, stdout):
    try:
        text = resume_text(Lightjob(root), repo)
        encoding = getattr(stdout, "encoding", None) or "utf-8"
        text = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
        stdout.write(text)
        stdout.flush()
    except Exception:
        return


def prune_text(app, dry_run=False, clones=False):
    result = app.prune(dry_run=dry_run, clones=clones)
    dirs = result["dirs"]
    drafts = result.get("drafts", 0)
    errors = result["errors"]
    if dirs == 0 and drafts == 0 and not errors:
        lines = [f"lightjob: nothing to prune (state {app.store.root})."]
    else:
        verb = "would prune" if dry_run else "pruned"
        extra = f", {drafts} missing draft(s)" if drafts > 0 else ""
        lines = [
            f"lightjob: {verb} {dirs} dir(s) across {result['jobs']} job(s), "
            f"{result['bytes']} bytes{extra} (state {app.store.root})."
        ]
    for item in errors:
        lines.append(f"error {item['job']} {item['path']}: {item['error']}")
    for item in result.get("kept", []):
        lines.append(f"kept {item['job']} {item['path']}: {item['why']}")
    for item in result.get("broken", []):
        lines.append(f"broken {item['job']}: {item['error']}")
    return "\n".join(lines) + "\n", bool(errors)


def print_prune(root, dry_run, stdout, clones=False):
    text, had_errors = prune_text(Lightjob(root), dry_run=dry_run, clones=clones)
    encoding = getattr(stdout, "encoding", None) or "utf-8"
    text = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
    stdout.write(text)
    stdout.flush()
    return had_errors


def tool_result(app, params):
    name = params.get("name")
    args = params.get("arguments") or {}
    if name not in TOOL_NAMES:
        return error_content(f"unknown tool {name!r}; tools/list gives the eighteen job_ tools")
    if not isinstance(args, dict):
        return error_content("arguments must be an object")
    allowed = set(TOOL_NAMES[name]["inputSchema"]["properties"])
    extra = sorted(set(args) - allowed)
    if extra:
        return error_content(f"{name} takes no argument {', '.join(extra)}; it takes {', '.join(sorted(allowed))}")
    missing = [k for k in TOOL_NAMES[name]["inputSchema"].get("required", []) if k not in args]
    if missing:
        return error_content(f"{name} needs the argument(s) {', '.join(missing)}")
    if "job" in args and isinstance(args["job"], int) and not isinstance(args["job"], bool):
        args = {**args, "job": str(args["job"])}
    try:
        value = call_tool(app, name, args)
    except LightjobError as exc:
        return error_content(str(exc))
    content = [{"type": "text", "text": dumps(value)}]
    if name == "job_judge":
        content += evidence_images(value)
    if name in CLEAR_TOOLS and (name != "job_merge" or value.get("merged") is True):
        content.append({"type": "text", "text": clear_hint(app, name, value.get("job", value.get("id")))})
    return {"content": content, "isError": False}


def error_content(message):
    return {"content": [{"type": "text", "text": message}], "isError": True}


def handle(app, message):
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or "method" not in message:
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
    if "id" not in message:
        return None
    method = message["method"]
    raw_params = message.get("params")
    if raw_params is not None and not isinstance(raw_params, dict):
        return {"jsonrpc": "2.0", "id": message["id"],
                "error": {"code": -32602, "message": "invalid params"}}
    params = raw_params or {}
    if method == "initialize":
        asked = params.get("protocolVersion")
        result = {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "lightjob", "version": __version__},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        try:
            result = tool_result(app, params)
        except Exception:
            result = error_content("internal error in lightjob:\n" + traceback.format_exc())
    else:
        return {"jsonrpc": "2.0", "id": message["id"],
                "error": {"code": -32601, "message": f"method {method!r} not found"}}
    return {"jsonrpc": "2.0", "id": message["id"], "result": result}


def serve(app, stdin, stdout):
    write_lock = threading.Lock()
    work = queue.Queue()

    def send(response):
        if response is None:
            return
        data = (dumps(response) + "\n").encode("utf-8")
        with write_lock:
            stdout.write(data)
            stdout.flush()

    def worker():
        while True:
            item = work.get()
            if item is None:
                return
            send(handle(app, item))

    thread = threading.Thread(target=worker)
    thread.start()
    try:
        for raw in stdin:
            if not raw.strip():
                continue
            try:
                message = json.loads(raw)
            except ValueError:
                send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
                continue
            if isinstance(message, dict) and message.get("method") == "tools/call":
                work.put(message)
            else:
                send(handle(app, message))
    finally:
        work.put(None)
        thread.join()


def state_dir(explicit, environ):
    if explicit:
        return Path(explicit).absolute(), "--dir"
    chosen = environ.get("LIGHTJOB_DIR")
    if chosen:
        return Path(chosen).absolute(), "LIGHTJOB_DIR"
    return (Path.home() / ".lightjob").absolute(), "home"


def main(argv=None, stdout=None, stderr=None):
    parser = argparse.ArgumentParser(prog="lightjob", description="A minimal MCP server for small build jobs.")
    parser.add_argument("--dir", default=None,
                        help="state directory (default: $LIGHTJOB_DIR when set and not empty, else .lightjob in the home directory)")
    parser.add_argument("--judge-one", nargs=2, metavar=("JOB", "N"),
                        help="judge delivery N of JOB, write its report and exit; speaks no MCP")
    parser.add_argument("--resume", action="store_true",
                        help="print the unfinished jobs and drafts and exit; speaks no MCP")
    parser.add_argument("--repo", default=None, help="with --resume: only the jobs and drafts of this repository")
    parser.add_argument("--prune", action="store_true",
                        help="remove finished judge work directories and exit; speaks no MCP")
    parser.add_argument("--dry-run", action="store_true",
                        help="with --prune: report what would be removed without deleting anything")
    parser.add_argument("--clones", action="store_true",
                        help="with --prune: also remove clean, fully delivered worker clones of paid merged jobs")
    args = parser.parse_args(argv)
    if args.repo is not None and not args.resume:
        parser.error("--repo needs --resume")
    if args.dry_run and not args.prune:
        parser.error("--dry-run needs --prune")
    if args.clones and not args.prune:
        parser.error("--clones needs --prune")
    if args.resume and args.judge_one is not None:
        parser.error("--resume cannot be combined with --judge-one")
    if args.prune and args.resume:
        parser.error("--prune cannot be combined with --resume")
    if args.prune and args.repo is not None:
        parser.error("--prune cannot be combined with --repo")
    if args.prune and args.judge_one is not None:
        parser.error("--prune cannot be combined with --judge-one")
    root, source = state_dir(args.dir, os.environ)
    if args.resume:
        print_resume(root, args.repo, sys.stdout if stdout is None else stdout)
        return
    if args.prune:
        if print_prune(root, args.dry_run, sys.stdout if stdout is None else stdout, clones=args.clones):
            sys.exit(1)
        return
    stderr = sys.stderr if stderr is None else stderr
    stderr.write(f"lightjob: state directory {root} (from {source})\n")
    stderr.flush()
    if args.judge_one is not None:
        job_id, n = args.judge_one
        sys.exit(Lightjob(root).run_judging(job_id, int(n)))
    serve(Lightjob(root), sys.stdin.buffer, sys.stdout.buffer)


if __name__ == "__main__":
    main()
