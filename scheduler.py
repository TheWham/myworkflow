"""Turn-aware dispatch. Only the initial caller sends. All observers use reconcile()."""
from pathlib import Path
import re
import time
import uuid

from team_core import FINISHED, command, digest, event, journal, live, read, snapshot
import context_guard
import diagrams
import full_flow as full
import team_skills

# role, conventional report, positive and negative verdicts
STEPS = {
    "SPEC": ("codex", "spec-review", "APPROVED", ["REVISE_SPEC", "NEEDS_DISCUSSION"]),
    "DESIGN": ("codex", "diagram-design", "DONE", []),
    "CALIBRATE": ("codex", "diagram-final", "DONE", []),
    "RED": ("claude", "test-report", "RED_READY", []),
    "GREEN": ("hydrogen", "exec-summary", "DONE", []),
    "LIGHT": ("claude", "exec-summary", "DONE", ["FAIL"]),
    "VERIFY": ("claude", "test-report", "PASS", ["FAIL"]),
    "REVIEW": ("codex", "review", "APPROVED", ["CHANGES_REQUESTED", "NEEDS_DISCUSSION"]),
    "DISCUSS": ("codex", "review-discussion", "CONSENSUS_REACHED", ["STILL_DISAGREE"]),
    "DEBUG": ("codex", "diagnosis", "DONE", []),
    "LOG": ("claude", "log-analysis", "DONE", []),
    "ADVISOR": ("claude", "advice", "DONE", []),
}
ROUTES = {
    "Explore": [], "Direct": ["LIGHT", "VERIFY"], "Fast": ["GREEN", "VERIFY"],
    "Standard": ["RED", "GREEN", "VERIFY", "REVIEW"],
    "Full": ["GRILL"], "Debug": ["DEBUG"]
}


def classify(o):
    if o.get("HighRisk") or o.get("CrossModule"):
        return "Full"
    if o.get("ExploreOnly"):
        return "Explore"
    if o.get("Uncertain"):
        return "Debug"
    if o.get("Small") and o.get("Verifiable"):
        return "Fast" if o.get("Independent") else "Direct"
    return "Standard"


def plan_hash(task):
    return full.document(task, "plan.md")


def gate(flow):
    flow["waiting_since"] = time.time()
    flow.pop("approved", None)


def update(task, o):
    with journal(task) as f:
        if any(not r.get("end") for r in f["runs"]):
            if o.get("Abandon"):
                r = next(r for r in f["runs"] if r["id"] == o["Abandon"] and not r.get("end"))
                r.update(end=time.time(), result="ABANDONED")
                event(task, "manual-abandon", id=r["id"])
                return
            raise ValueError("pending run, resume waiting")
        if o.get("Route"):
            mode = o["Route"].title()
            if mode == "Auto":
                mode = classify(o)
            if (o.get("HighRisk") or o.get("CrossModule")) and mode != "Full":
                raise ValueError("Full required")
            restart = mode == f["mode"] == "Full"
            if not restart and (f["mode"] not in ("Legacy", "Explore", "Debug") or f.get("next")):
                raise ValueError("route already active")
            f.update(mode=mode, next=ROUTES[mode].copy())
            if mode == "Full":
                full.start(task, f)
            elif mode in ("Explore", "Debug"):
                team_skills.grant(task, "neon", "EXPLORE" if mode == "Explore" else "TRIAGE")
            if mode not in ("Explore", "Debug", "Full"):
                gate(f)
            if mode == "Explore":
                f["completed"] = time.time()
            else:
                f.pop("completed", None)
            event(task, "route", mode=mode)
        elif o.get("CompleteStage"):
            full.complete(task, f, o)
        elif o.get("Approve"):
            if f["mode"] == "Full":
                if not f.get("waiting_since"):
                    raise ValueError("no approval pending")
                full.check_bundle(task, f)
            if f.get("approved") and f["next"] and f["approved"] != plan_hash(task):
                gate(f)
            if not f.get("waiting_since"):
                raise ValueError("no approval pending")
            f["approved"] = plan_hash(task)
            f["human_seconds"] += time.time() - f.pop("waiting_since")
            event(task, "approved", plan=f["approved"], tickets=f.get("ticket_hash"), design=f.get("design"))
        elif o.get("NextSlice") and f["mode"] == "Full":
            raise ValueError("tickets now advance automatically after VERIFY")
        else:
            raise ValueError("invalid transition")


def advance(task, f, run):
    step, result = run["stage"], run["result"]
    if step not in f["next"] or result in ("BLOCKED", "INVALID", "CHANGED"):
        return
    if result != STEPS[step][2]:
        if result == "REVISE_SPEC":
            f["next"] = ["TO_SPEC"]
            team_skills.grant(task, "neon", "TO_SPEC")
        elif result in ("NEEDS_DISCUSSION", "STILL_DISAGREE"):
            if step != "DISCUSS":
                f["discussion_target"] = step
            f["next"] = ["DISCUSS", f["discussion_target"]]
        else:
            f["repair"] = True
            team_skills.grant(task, "neon", "TRIAGE")
            f["next"] = ["LIGHT", "VERIFY"] if f["mode"] == "Direct" else ["GREEN", "VERIFY"]
            if f["mode"] in ("Standard", "Full"):
                f["next"].append("REVIEW")
        return
    if f["mode"] == "Full":
        full.advance(task, f, run)
    else:
        f["next"].remove(step)
    if not f["next"]:
        f["completed"] = time.time()


def baseline(path):
    if not path.is_file():
        return None
    return [path.stat().st_mtime_ns, digest(path.read_bytes())]


def validate(run, path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2_000_000:
        return None
    data = path.read_bytes()
    if run["baseline"] and digest(data) == run["baseline"][1]:
        return None
    text = data.decode("utf-8-sig", "replace").strip()
    ids = re.findall(r"(?mi)^RUN_ID:[ \t]*(\S+)[ \t]*\r?$", text)
    status = re.findall(r"(?mi)^STATUS:[ \t]*(.*)$", text)
    ends = re.findall(r"(?mi)^END_RUN:[ \t]*(\S+)[ \t]*\r?$", text)
    if ids != [run["id"]] or ends != ids or len(status) != 1 or not text.endswith("END_RUN: " + ids[0]):
        return None
    value = status[0].strip()
    body = [s for s in text.splitlines() if s.strip() and not s.startswith(("RUN_ID:", "STATUS:", "END_RUN:", "#"))]
    if (not text.startswith("RUN_ID: " + run["id"]) or not body or value not in run["allowed"]
            or not full.verify_criteria(run, value, text)):
        return None
    return value, data


def reconcile(task, rid, current):
    with journal(task) as f:
        r = next(r for r in f["runs"] if r["id"] == rid)
        if r.get("end"):
            return r
        status = current["status"]
        if current["id"] != r["target"]:
            status = "offline"
        r["status"] = status
        if status not in FINISHED or current.get("seq") is None or current["seq"] <= r["seq"]:
            return r
        verdict = validate(r, task / r["file"])
        if not verdict:
            r["status"] = "missing_or_invalid"
            return r
        result, data = verdict
        if f["mode"] == "Full" and r["stage"] in f["next"]:
            try:
                full.assignment(task, f, r["stage"], r.get("ticket"))
                if result == r["positive"] and r["stage"] in ("DESIGN", "CALIBRATE"):
                    paths = diagrams.sources(task, f, r["stage"])
                    diagrams.fingerprint(paths)
                    for path in paths:
                        if baseline(path) == r["diagram_baselines"].get(path.name):
                            raise ValueError("stale diagram " + path.name)
            except ValueError as exc:
                r["reason"] = str(exc)
                result = "INVALID"
        if r.get("snapshot") and snapshot(task.parent.parent) != r["snapshot"]:
            result = "CHANGED"
        archive = task / "rounds" / rid
        archive.mkdir(parents=True, exist_ok=True)
        (archive / r["file"]).write_bytes(data)
        r.update(end=time.time(), result=result, ok=result == r["positive"])
        if r["stage"] == "ADVISOR":
            health = read(task / "health.json", {})
            after = health.get("agents", {}).get("claude", {}).get("cost")
            if after is not None and r.get("cost_before") is not None and after > r["cost_before"]:
                r["cost"] = after - r["cost_before"]
        # A concurrent review is applicable only after matching verification passes.
        if r.get("snapshot") and r["stage"] == "REVIEW" and "VERIFY" in f["next"]:
            if any(not x.get("end") and x["stage"] == "VERIFY" for x in f["runs"]):
                f["deferred"] = r["id"]
        else:
            advance(task, f, r)
            if r["stage"] == "VERIFY" and "deferred" in f:
                deferred = f.pop("deferred")
                review = next(x for x in f["runs"] if x["id"] == deferred)
                if r["ok"] and review["snapshot"] == r.get("snapshot"):
                    advance(task, f, review)
        event(task, "finished", id=rid, result=result)
        return r


def prepare(task, path, runtime, o, current):
    state = read(task / "state.json", {})
    name = o["Agent"]
    agent = next(((k, v) for k, v in state.get("agents", {}).items() if v["name"] == name), None)
    if state and runtime != ("tui" if state.get("runtime", "tui") == "tui" else "desktop"):
        raise ValueError("wrong runtime")
    if state and (not agent or (agent[1].get("pane_id") or agent[1].get("id")) != current["id"]):
        raise ValueError("agent identity mismatch")
    if current["status"] not in FINISHED or current["seq"] is None or not current["id"]:
        raise ValueError("target busy, blocked or unavailable")
    prompt = o.get("Prompt", "")
    stage = o.get("Stage", "").upper()
    if not stage:
        stage = "RED" if re.search(r"\bMODE:\s*RED\b", prompt, re.I) else next(
            (k for k, step in STEPS.items() if step[1] == path.stem), "CUSTOM")
    role, filename, positive, negative = STEPS.get(stage, ("custom", path.stem, "DONE", []))
    if path.name != filename + ".md" or path.is_symlink():
        raise ValueError("wrong role or report")
    rid = uuid.uuid4().hex
    with journal(task) as f:
        ticket = None
        if f["mode"] == "Full" and o.get("Parallel"):
            raise ValueError("Full review requires independent verification first")
        active = [r for r in f["runs"] if not r.get("end")]
        if active and not (len(active) == 1 and o.get("Parallel") and active[0].get("snapshot")
                           and {stage, active[0]["stage"]} == {"VERIFY", "REVIEW"}):
            raise ValueError("pending run, use wait-agent")
        if (state.get("monitor") or state.get("version") == "2.1") and f["mode"] == "Legacy":
            raise ValueError("select -Route first")
        if stage in ("DESIGN", "CALIBRATE") and f["mode"] != "Full":
            raise ValueError("diagram stages require Full")
        if stage == "ADVISOR":
            incidents = read(task / "incidents.json", [])
            item = next((i for i in incidents if i["id"] == o.get("Incident")), None)
            if not item or any(r["stage"] == stage for r in f["runs"]):
                raise ValueError("unknown incident or Advisor budget exhausted")
            if not re.fullmatch(r"[a-z0-9_-]{1,48}", item["kind"]) or item["role"] not in state["agents"]:
                raise ValueError("invalid incident")
            prompt = (f"MODE: ADVISOR. Analyze {item['kind']} for {item['role']} from this summary only. "
                      "No tools except writing the report. Suggest one check, escalate root cause to Codex or policy to Neon.")
        elif f["mode"] != "Legacy" and stage not in ("DEBUG", "LOG"):
            if not f["next"] or stage != f["next"][0]:
                if not (active and o.get("Parallel") and stage == "REVIEW" and f["next"] == ["VERIFY", "REVIEW"]):
                    raise ValueError("wrong stage")
            if f["mode"] == "Full":
                ticket = full.assignment(task, f, stage, o.get("TicketId"))
                if ticket:
                    role = ticket["executor" if stage == "GREEN" else "verifier"]
                    prompt += f" Ticket {ticket['id']} only. Read tickets.json and address every acceptance criterion."
                if stage in ("DESIGN", "CALIBRATE"):
                    targets = ", ".join(str(p) for p in diagrams.sources(task, f, stage))
                    prompt += f" Write self-contained uncompressed Draw.io XML to {targets}. Local only."
            elif f.get("approved") != plan_hash(task):
                raise ValueError("approval missing or plan changed")
            elif f["mode"] in ("Direct", "Fast"):
                role = "hydrogen" if stage == "VERIFY" else "claude"
        if (agent and agent[0] != role) or (not agent and f["mode"] != "Legacy"):
            raise ValueError("wrong role or missing team identity")
        context_guard.check_dispatch(task, f, role)
        if agent and stage != "ADVISOR":
            kind = ticket and ticket["kind"]
            if stage == "VERIFY" and f["mode"] in ("Standard", "Direct", "Fast"):
                plan = (task / "plan.md").read_text(encoding="utf-8-sig")
                if re.search(r"(?im)^[ \t]*VERIFY:[ \t]*web[ \t]*$", plan):
                    kind = "web"
            manifest = team_skills.grant(task, role, stage, kind)
            role_file = next(Path(__file__).with_name("prompts").glob("??-" + role + "-*.md"))
            prompt += (f" Read '{role_file}', '{task / 'plan.md'}' and only this stage's SKILL.md paths"
                       f" in '{manifest}' directly. Role and workflow restrictions take precedence."
                       " No commits, publishing or delegation.")
            prompt += context_guard.resume(task, f, role)
        if stage == "DISCUSS":
            if f["discussions"] >= 2:
                raise ValueError("discussion limit")
            f["discussions"] += 1
        if stage in ("GREEN", "LIGHT") and (f.get("repair") or o.get("Fix")):
            if f["fixes"] >= 3:
                raise ValueError("fix limit")
            f["fixes"] += 1
            f["repair"] = False
        run = dict(id=rid, stage=stage, role=role, agent=name, runtime=runtime, file=path.name,
                   target=current["id"], seq=current["seq"], baseline=baseline(path), sent=time.time(),
                   positive=positive, allowed=[positive, *negative, "BLOCKED"], status="sent", slice=f["slice"])
        if ticket:
            run["ticket"] = ticket["id"]
            if stage == "VERIFY":
                run["criteria"] = ticket["criteria"]
                prompt += (f" Report all {run['criteria']} criteria in order, one line per criterion:"
                           " AC 1 PASS evidence (or AC 1 FAIL evidence), numbering from 1.")
        if stage == "SPEC":
            run["plan"] = plan_hash(task)
        if stage in ("DESIGN", "CALIBRATE"):
            paths = diagrams.sources(task, f, stage)
            if any(p.is_symlink() for p in paths):
                raise ValueError("unsafe diagram path")
            run["diagram_baselines"] = {p.name: baseline(p) for p in paths}
        if stage == "ADVISOR":
            health = read(task / "health.json", {})
            run["cost_before"] = health.get("agents", {}).get(role, {}).get("cost")
        if o.get("Parallel"):
            if stage not in ("VERIFY", "REVIEW"):
                raise ValueError("parallel only for frozen review/verification")
            run["snapshot"] = snapshot(task.parent.parent)
            if active and active[0]["snapshot"] != run["snapshot"]:
                raise ValueError("code changed")
            prompt += " Frozen snapshot. Do not edit code or tests."
        f["runs"].append(run)
        event(task, "dispatch", id=rid, role=role, stage=stage)
    if runtime == "desktop" and role == "codex" and state.get("monitor"):
        prompt += f" Write only the value of $env:CODEX_THREAD_ID to '{task / 'codex.id'}' for local metrics."
    hint = read(task / "health.json", {}).get("hints", {}).get(role, "")
    if hint == "handoff":
        prompt += " At next safe boundary prepare a short context handoff."
    prompt += (f" Stage {stage}. Replace '{path}' with your report. Separate lines: RUN_ID: {rid}, "
               f"STATUS: one of {'/'.join(run['allowed'])}, substantive evidence, final line END_RUN: {rid}")
    return run, prompt


def dispatch(runtime, o, resume=False):
    name = o["Agent"]
    timeout = o.get("TimeoutMs", 600000) / 1000
    deadline = time.monotonic() + timeout
    if not o.get("ExpectedFile"):
        if o.get("Stage") or o.get("RunId") or o.get("TicketId"):
            raise ValueError("managed dispatch or resume requires -ExpectedFile")
        if resume:
            while True:
                current = live(runtime, name)
                status = current["status"]
                if status in (*FINISHED, "blocked") or time.monotonic() >= deadline:
                    if status in FINISHED:
                        context_guard.check_interactive(runtime, name, current)
                    return dict(status=status, ok=status in FINISHED)
                time.sleep(1)
        # Compatibility for interactive commands with no handoff. No workflow transition.
        before = live(runtime, name)
        if before["status"] not in FINISHED:
            return dict(ok=False, status=before["status"])
        context_guard.check_interactive(runtime, name, before)
        args = (["hc", "send", before["id"], o["Prompt"], "--json"] if runtime == "desktop"
                else ["herdr", "agent", "prompt", name, o["Prompt"]])
        rid = uuid.uuid4().hex
        if not command(*args):
            return dict(ok=False, id=rid, status="delivery-uncertain")
        while time.monotonic() < deadline:
            current = live(runtime, name)
            if current["id"] == before["id"] and current["status"] in FINISHED and current["seq"] > before["seq"]:
                return dict(ok=True, id=rid, status=current["status"])
            if current["status"] == "blocked":
                return dict(ok=False, id=rid, status="blocked")
            time.sleep(.5)
        return dict(ok=False, id=rid, status="timeout")
    path = Path(o["ExpectedFile"]).absolute()
    task = path.parent
    if resume:
        runs = read(task / "workflow.json", {}).get("runs", [])
        run = next((r for r in reversed(runs) if r["file"] == path.name), None)
        if (not run or run["agent"] != name or run["runtime"] != runtime or
                (o.get("RunId") and run["id"] != o["RunId"])):
            raise ValueError("no matching dispatch")
        if run.get("ok"):
            archive = task / "rounds" / run["id"] / run["file"]
            if not validate(run, path) or archive.read_bytes() != path.read_bytes():
                raise ValueError("report changed since completion")
    else:
        run, prompt = prepare(task, path, runtime, o, live(runtime, name))
        args = (["hc", "send", run["target"], prompt, "--json"] if runtime == "desktop"
                else ["herdr", "agent", "prompt", name, prompt])
        if not command(*args, timeout=max(1, min(timeout, 30))):
            event(task, "delivery-uncertain", id=run["id"])
            return dict(id=run["id"], status="delivery-uncertain", ok=False)
    while True:
        r = reconcile(task, run["id"], live(runtime, name))
        if r.get("end") or r["status"] in ("blocked", "missing_or_invalid", "offline"):
            return r
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            event(task, "timeout", id=r["id"])
            return dict(r, status="timeout", ok=False)
        time.sleep(min(remaining, max(.1, o.get("PollIntervalSec", 2))))
