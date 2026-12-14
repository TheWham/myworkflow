"""Persist maintenance separately from business runs, under the same scheduler lock."""
import time
import uuid
from pathlib import Path

import team_skills
from team_core import FINISHED, HOME, command, digest, event, journal, live, read, save

TIMEOUT = 180


def latest(flow, role):
    return next((op for op in reversed(flow.get("compactions", [])) if op["role"] == role), {})


def check_dispatch(task, flow, role):
    op = latest(flow, role)
    if op.get("status") in ("pending", "confirm"):
        raise ValueError(f"{role} compaction {op['status']}, check -Context before dispatch")
    m = read(task / "health.json", {}).get("agents", {}).get(role, {})
    if (m.get("context") or 0) >= 92 or flow.get("holds", {}).get(role):
        raise ValueError(f"{role} context >=92%, recover before new dispatch")
    if m.get("error") in ("session-changed", "session-mismatch", "duplicate-session"):
        raise ValueError("confirm session identity before continuing")


def check_interactive(runtime, name, current):
    """Unmanaged helper calls must not race a managed run or a /compact turn."""
    local = [p.parent for p in Path(".herdr-flow").glob("*/state.json")]
    for task in dict.fromkeys(local + [Path(p) for p in read(HOME / "recent.json", [])]):
        state = read(task / "state.json", {})
        if (state.get("runtime") == "tui") != (runtime == "tui"):
            continue
        for role, a in state.get("agents", {}).items():
            if a["name"] == name and (a.get("pane_id") or a.get("id")) == current["id"]:
                f = read(task / "workflow.json", {})
                check_dispatch(task, f, role)
                if any(r["role"] == role and not r.get("end") for r in f.get("runs", [])):
                    raise ValueError("pending business report, use wait-agent with -ExpectedFile")
                return


def checkpoint(task, f, role, handoff=False):
    runs = f["runs"]
    evidence = [dict(stage=r["stage"], role=r["role"], ticket=r.get("ticket"),
                     result=r["result"], report=f"rounds/{r['id']}/{r['file']}")
                for r in runs if r.get("end")][-8:]
    summary = dict(task=task.name, role=role, mode=f["mode"], plan="plan.md",
                   approved=f.get("approved"), next=f["next"], verified=f.get("verified", []),
                   active=[r["id"] for r in runs if not r.get("end")], evidence=evidence,
                   fixes=f["fixes"], discussions=f["discussions"])
    if f.get("tickets"):
        summary.update(tickets="tickets.json", remaining=[t["id"] for t in f["tickets"]
                                                        if t["id"] not in summary["verified"]])
    if handoff:
        summary["suggested_skills"] = list(team_skills.MATRIX.get((f["next"] or [""])[0], {}).get(role, ()))
        summary["recovery"] = ("Read current workflow.json, plan and archived evidence. Confirm scope and "
                               "approval. Resume active run via wait-agent only. Never resend or auto-restart.")
    path = task / (role + (".handoff.json" if handoff else ".checkpoint.json"))
    if read(path) != summary:
        save(path, summary)
        event(task, "handoff" if handoff else "checkpoint", role=role)
    return path


def related(task, prior):
    source = task.parent / prior
    if (source.name != prior or source.resolve().parent != task.parent.resolve() or source.resolve() == task.resolve()
            or not (source / "workflow.json").is_file()):
        raise ValueError("use an existing related task in this project")
    return source


def resume(task, flow, role):
    if any(r["role"] == role for r in flow["runs"]) and not latest(flow, role):
        return ""
    prior = read(task / "state.json", {}).get("related")
    source = task if latest(flow, role) or not prior else related(task, prior)
    path = source / f"{role}.handoff.json"
    if path.is_file():
        return f" Read '{path}' for background only. Follow current workflow.json and approval."
    return ""


def reference(task, prior):
    if prior:
        source = related(task, prior)
        with journal(source) as flow:
            for role in team_skills.MATRIX["HANDOFF"]:
                checkpoint(source, flow, role, True)


def settled(task, op, result, why, after=None):
    op.update(status=result, reason=why, end=time.time(), after=after)
    event(task, "compact-" + result, role=op["role"], id=op["id"], reason=why)


def observe(task, role, current, metric, manual=False):
    # Reservation is durable before sending. Even a crash after send cannot replay /compact.
    now = time.time()
    ctx = metric.get("context")
    stamp = metric.get("context_at", metric.get("at")) or 0
    state = read(task / "state.json")
    agent = state["agents"][role]
    runtime = "tui" if state["runtime"] == "tui" else "desktop"
    target = agent.get("pane_id") or agent.get("id")
    session = metric.get("session_key")
    matches = not current.get("session") or digest(current["session"].encode()) == session
    fresh = ctx is not None and 0 <= now-stamp <= 300 and session and matches and not metric.get("error")
    same = current.get("id") == target and target
    idle = same and current["status"] in FINISHED and current.get("seq") is not None
    with journal(task) as f:
        op = latest(f, role)
        if ctx is not None and ctx >= 92:
            f.setdefault("holds", {}).setdefault(role, session)
        elif fresh and same and f.get("holds", {}).get(role) in (None, session):
            f.get("holds", {}).pop(role, None)
        if op.get("status") == "pending":
            if not same or (session and session != op["session"]) or metric.get("error") in (
                    "session-changed", "session-mismatch", "duplicate-session"):
                settled(task, op, "confirm", "identity changed")
            elif idle and fresh and stamp > op["sent"] and ctx < min(90, op["before"]):
                settled(task, op, "verified", "fresh context decreased", ctx)
            elif now-op["sent"] >= TIMEOUT or current["status"] == "blocked":
                settled(task, op, "confirm", "no verified decrease or blocked")
            return op
        if manual or (ctx is not None and ctx >= 75):
            checkpoint(task, f, role)
        if manual or (ctx is not None and ctx >= 85):
            checkpoint(task, f, role, True)
        if not manual:
            if op.get("status") == "confirm":
                return op
            if (not f.get("auto_compact", True) or not f.get("next") or f.get("completed")
                    or not fresh or ctx < 90 or (task / "stop.monitor").exists()):
                return
            if op and stamp <= op["end"]:
                return
        if (not idle or not fresh or any(r["role"] == role and not r.get("end") for r in f["runs"])):
            if manual:
                raise ValueError("need a safe idle boundary, no pending report and fresh session metrics")
            return
        if op and not manual and session != op["session"]:
            return
        if (manual and op.get("status") == "confirm" and session == op["session"]
                and stamp > op["sent"] and ctx < min(90, op["before"])):
            settled(task, op, "verified", "operator confirmed recovery", ctx)
            return op
        op = dict(id=uuid.uuid4().hex, role=role, before=ctx, sent=now, session=session,
                  target=target, seq=current["seq"], manual=manual, status="pending")
        f.setdefault("compactions", []).append(op)
        event(task, "compact-request", id=op["id"], role=role, manual=manual)
    check = live(runtime, agent["name"])
    if (check["id"] == target and check["status"] in FINISHED and check.get("seq") == op["seq"]
            and check.get("session") == current.get("session") and check.get("pid") == current.get("pid")):
        args = (["hc", "send", target, "/compact", "--if", "idle", "--json"] if runtime == "desktop"
                else ["herdr", "agent", "prompt", target, "/compact"])
        if command(*args):
            return op
    with journal(task) as f:
        op = latest(f, role)
        if op["status"] == "pending":
            settled(task, op, "confirm", "delivery uncertain or terminal changed")
        return op


def control(task, o):
    role = o.get("Agent")
    if o.get("Compact") or o.get("Handoff"):
        if not role:
            raise ValueError("specify -Agent")
        if o.get("Handoff"):
            with journal(task) as f:
                print(checkpoint(task, f, role, True))
            return
        state = read(task / "state.json")
        h = read(task / "health.json", {})
        if time.time()-h.get("at", 0) > 10 or (task / "stop.monitor").exists():
            raise ValueError("start the monitor to verify compaction")
        runtime = "tui" if state["runtime"] == "tui" else "desktop"
        current = live(runtime, state["agents"][role]["name"])
        op = observe(task, role, current, h.get("agents", {}).get(role, {}), True)
        print(role, op["id"], op["status"], "check -CompactionHistory")
        if op["status"] == "confirm":
            raise ValueError("check terminal and confirm manually before retry")
    else:
        with journal(task) as f:
            f["auto_compact"] = bool(o.get("EnableAutoCompact"))
            event(task, "auto-compact", enabled=f["auto_compact"])
            print("auto compact", f["auto_compact"])
