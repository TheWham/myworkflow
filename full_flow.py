"""Neon's local planning steps and approved Full ticket queue."""
import json
import re
import time

import diagrams
import team_skills
from team_core import digest, event

PLANNING = ("GRILL", "TO_SPEC", "TICKETS")


def document(task, name):
    path = task / name
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"finish {name} first")
    data = path.read_bytes()
    text = data.decode("utf-8-sig").strip()
    if not text or re.search(r"(?im)^status:\s*(draft|pending)\b", text):
        raise ValueError(f"finish {name} first")
    return digest(data)


def tickets(task):
    path = task / "tickets.json"
    if path.is_symlink() or not path.is_file():
        raise ValueError("missing tickets.json")
    data = path.read_bytes()
    rows = json.loads(data.decode("utf-8-sig"))
    if not isinstance(rows, list) or not rows:
        raise ValueError("expected non-empty ticket array")
    pending = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("expected ticket object")
        key = row.get("id")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", key) or key in pending:
            raise ValueError("invalid or duplicate ticket id")
        risk, size = row.get("risk"), row.get("size")
        if risk not in ("low", "normal", "high") or size not in ("small", "medium", "large"):
            raise ValueError(f"{key} needs risk and size")
        deps, checks = row.get("depends"), row.get("acceptance")
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
            raise ValueError(f"{key} needs depends array")
        if not isinstance(checks, list) or not checks or not all(isinstance(c, str) and c.strip() for c in checks):
            raise ValueError(f"{key} needs concrete acceptance criteria")
        small = risk == "low" and size == "small"
        roles = dict(executor="claude" if small else "hydrogen", verifier="hydrogen" if small else "claude")
        if any(row.get(k, v) != v for k, v in roles.items()):
            raise ValueError(f"invalid role assignment for {key}")
        if row.get("kind", "code") not in ("code", "web"):
            raise ValueError("invalid ticket kind")
        pending[key] = dict(id=key, depends=deps, risk=risk, size=size, criteria=len(checks),
                            kind=row.get("kind", "code"), **roles)
    ordered = []
    done = set()
    while pending:
        ready = [key for key, row in pending.items() if done.issuperset(row["depends"])]
        if not ready:
            raise ValueError("unknown or cyclic ticket dependencies")
        for key in ready:
            ordered.append(pending.pop(key))
            done.add(key)
    return ordered, digest(data)


def start(task, f):
    for k in ("approved", "reviewed", "waiting_since", "design", "final", "ticket_hash",
              "requirements", "spec", "repair", "discussion_target", "completed"):
        f.pop(k, None)
    f.update(next=["GRILL"], diagrams=[], tickets=[], verified=[], slice=1)
    team_skills.grant(task, "neon", "GRILL")


def check_spec(task, f):
    if (document(task, "requirements.md") != f["requirements"]
            or document(task, "plan.md") != f["spec"]):
        raise ValueError("requirements or spec changed, restart -Route Full")


def check_design(task, f):
    check_spec(task, f)
    if f.get("reviewed") != f["spec"]:
        raise ValueError("spec review required")
    if f["diagrams"] and diagrams.fingerprint(diagrams.sources(task, f, "DESIGN")) != f.get("design"):
        raise ValueError("design changed, restart -Route Full")


def check_bundle(task, f):
    check_design(task, f)
    rows, stamp = tickets(task)
    if rows != f["tickets"] or stamp != f["ticket_hash"]:
        raise ValueError("ticket set changed, restart -Route Full")


def complete(task, f, o):
    stage = o["CompleteStage"].upper()
    if f["mode"] != "Full" or f["next"] != [stage] or stage not in PLANNING:
        raise ValueError("wrong planning stage")
    if stage == "GRILL":
        f["requirements"] = document(task, "requirements.md")
        f["next"] = ["TO_SPEC"]
    elif stage == "TO_SPEC":
        if document(task, "requirements.md") != f["requirements"]:
            raise ValueError("requirements changed, restart -Route Full")
        f["spec"] = document(task, "plan.md")
        kinds = [s.strip().lower() for s in o.get("DiagramTypes", "").split(",") if s.strip()]
        if not set(kinds) <= set(diagrams.TYPES) or len(kinds) != len(set(kinds)):
            raise ValueError("invalid diagram types")
        f.update(diagrams=kinds, next=["SPEC"])
    else:
        check_design(task, f)
        rows, stamp = tickets(task)
        f.update(tickets=rows, ticket_hash=stamp, waiting_since=time.time(), next=["GREEN", "VERIFY"])
    if f["next"][0] in PLANNING:
        team_skills.grant(task, "neon", f["next"][0])
    event(task, "planned", stage=stage)


def active(f):
    return next((t for t in f["tickets"] if t["id"] not in f["verified"]), None)


def verify_criteria(run, verdict, text):
    if "criteria" not in run or verdict == "BLOCKED":
        return True
    results = re.findall(r"(?m)^AC ([0-9]+) (PASS|FAIL) [^\s].*$", text)
    if [index for index, _ in results] != [str(i+1) for i in range(run["criteria"])]:
        return False
    return (verdict == "PASS") == all(status == "PASS" for _, status in results)


def assignment(task, f, stage, key):
    if stage == "SPEC" or stage == "DISCUSS" and f.get("discussion_target") == "SPEC":
        check_spec(task, f)
        return
    if stage == "DESIGN":
        check_spec(task, f)
        if f.get("reviewed") != f["spec"]:
            raise ValueError("review required")
        return
    check_bundle(task, f)
    if f.get("approved") != f["spec"] or f.get("waiting_since"):
        raise ValueError("approval missing")
    if stage not in ("GREEN", "VERIFY"):
        if active(f):
            raise ValueError("verification pending")
        return
    if not active(f) and f.get("repair") and stage == "GREEN":
        # A final review fix also invalidates dependent verifications.
        if not key and len(f["tickets"]) == 1:
            key = f["tickets"][0]["id"]
        if key not in f["verified"]:
            raise ValueError("select review fix with -TicketId")
        invalid = {key}
        for t in f["tickets"]:
            if invalid.intersection(t["depends"]):
                invalid.add(t["id"])
        f["verified"] = [i for i in f["verified"] if i not in invalid]
    t = active(f)
    if not t or key and t["id"] != key or not set(t["depends"]) <= set(f["verified"]):
        raise ValueError("wrong ticket or unmet dependencies")
    return t


def advance(task, f, run):
    stage = run["stage"]
    if stage == "SPEC":
        f["reviewed"] = run["plan"]
        f["next"] = ["DESIGN" if f["diagrams"] else "TICKETS"]
    elif stage in ("DESIGN", "CALIBRATE"):
        paths = diagrams.sources(task, f, stage)
        f["design" if stage == "DESIGN" else "final"] = diagrams.fingerprint(paths)
        run["warnings"] = diagrams.export(paths)
        f["next"] = ["TICKETS"] if stage == "DESIGN" else []
    elif stage == "VERIFY":
        f["verified"].append(run["ticket"])
        if active(f):
            f["slice"] += 1
            f["next"] = ["GREEN", "VERIFY"]
        else:
            f["next"] = ["REVIEW"]
    elif stage == "REVIEW" and f["diagrams"]:
        f["next"] = ["CALIBRATE"]
    elif stage == "DISCUSS":
        f["next"] = [f.pop("discussion_target")]
    else:
        f["next"].remove(stage)
    if f["next"] and f["next"][0] in PLANNING:
        team_skills.grant(task, "neon", f["next"][0])
