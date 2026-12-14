"""Local watcher. Maintenance can submit /compact, never a business prompt."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import json
import os
import sqlite3
import subprocess
import threading
import time
import uuid

import telemetry as tm
import context_guard
from scheduler import reconcile
from team_core import HOME, ROLES, command, digest, event, live, read, save


def account(now):
    # Share quota polls across simultaneous teams.
    with contextlib.closing(sqlite3.connect(HOME / "quota.lock", timeout=15)) as db:
        db.execute("BEGIN IMMEDIATE")
        path = HOME / "account.json"
        previous = read(path, {})
        if now < previous.get("next", 0):
            return previous
        data = command("agy", "usage", "--json", timeout=12)
        pools = tm.quotas(data.get("quota") or data.get("quotas") or data, "agy")
        fails = 0 if pools else previous.get("fails", 0) + 1
        result = dict(pools=pools or previous.get("pools", {}), fails=fails,
                      next=now + 120 * 2**min(4, fails))
        save(path, result)
        return result


class Events:
    def __init__(self, team):
        self.team = team
        self.stop = threading.Event()
        self.process = None
        self.status = "connecting"
        self.reconnects = 0

    def follow(self):
        delay = 1
        while not self.stop.is_set():
            try:
                with subprocess.Popen(["hc", "events", "--json", "--label", "team=" + self.team],
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
                    self.process = proc
                    self.status = "connected"
                    if self.stop.is_set():
                        proc.terminate()
                    for line in proc.stdout:
                        if self.stop.is_set():
                            break
                        if line.strip():
                            delay = 1
                            self.changed.set()
            except OSError:
                pass
            self.status = "disconnected"
            if self.stop.wait(delay):
                break
            self.reconnects += 1
            delay = min(60, delay * 2)

    def start(self):
        self.changed = threading.Event()
        threading.Thread(target=self.follow, daemon=True).start()

    def close(self):
        self.stop.set()
        if self.process and self.process.poll() is None:
            self.process.terminate()


def threshold(value, levels, low=False):
    if value is None:
        return None
    return next((n for n in levels if (value <= n if low else value >= n)), None)


def hint(old, m, remaining):
    ctx = m.get("context") or 0
    growth = ctx - (old.get("context") or ctx)
    row = m.get("last") or [0, 0, 0]
    hot = row[0] and row[2] / row[0] > .8
    if remaining and (ctx >= 92 or ctx >= 85 and (not hot or growth >= 3)):
        return "handoff"
    return "retain"


def stall(elapsed):
    return "diagnose" if elapsed >= 600 else "observe" if elapsed >= 180 else None


def activity(runtime, name):
    args = (["hc", "read", name] if runtime == "desktop" else
            ["herdr", "agent", "read", name, "--source", "recent-unwrapped", "--lines", "16"])
    try:
        # Keep only a digest in memory. Ignore elapsed-time spinners.
        p = subprocess.run(args, timeout=3, capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if not p.returncode:
            import re
            return digest(re.sub(rb"\d+[hms]|\d+:\d+", b"", p.stdout[-2048:]))
    except (OSError, subprocess.TimeoutExpired):
        pass


def foreground(runtime, current):
    if runtime != "tui" or not current["id"]:
        return current.get("pid")
    data = command("herdr", "pane", "process-info", "--pane", current["id"])
    info = data.get("result", {}).get("process_info") or {}
    return tuple(p.get("pid") for p in info.get("foreground_processes") or [] if isinstance(p, dict))


def database():
    HOME.mkdir(exist_ok=True, parents=True)
    db = sqlite3.connect(HOME / "history.sqlite", timeout=5)
    db.execute("""CREATE TABLE IF NOT EXISTS tasks(
        id TEXT PRIMARY KEY, mode TEXT, finished REAL, seconds REAL, first_pass INTEGER,
        cost REAL, billing TEXT, inputs INTEGER, cached INTEGER, repairs INTEGER, human REAL,
        advisor REAL, valid INTEGER)""")
    db.execute("CREATE TABLE IF NOT EXISTS decisions(at REAL, proposal TEXT, action TEXT)")
    db.execute("""CREATE TABLE IF NOT EXISTS costs(
        task TEXT, role TEXT, amount REAL, billing TEXT, PRIMARY KEY(task,role))""")
    return db


def record(task, flow, metrics):
    if not flow.get("completed"):
        return
    roles = {r["role"] for r in flow["runs"]} | {"neon"}
    rows = [metrics.get(k, {}) for k in roles]
    inputs = sum(m.get("total", [0])[0] for m in rows)
    cached = sum(m.get("total", [0]*4)[2] for m in rows)
    cost = sum(m["cost"] for m in rows) if all("cost" in m for m in rows) else None
    billing = "unknown" if cost is None else ("actual" if all(m["billing"] == "actual" for m in rows) else "estimated")
    advice = [r for r in flow["runs"] if r["stage"] == "ADVISOR"]
    valid = bool(flow["runs"]) and all(r.get("result") not in (None, "ABANDONED", "CHANGED") for r in flow["runs"])
    key = digest(str(task).encode())[:16]
    with contextlib.closing(database()) as db, db:
        for role in roles:
            m = metrics.get(role, {})
            if "cost" in m:
                db.execute("INSERT OR REPLACE INTO costs VALUES(?,?,?,?)", (key, role, m["cost"], m["billing"]))
        db.execute("INSERT OR REPLACE INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            key, flow["mode"], flow["completed"],
            flow["completed"]-flow["started"], int(all(r.get("ok") for r in flow["runs"])),
            cost, billing, inputs, cached, flow["fixes"], flow["human_seconds"],
            advice[-1].get("cost") if advice else 0, int(valid)))


class Watch:
    def __init__(self, task):
        self.task = task
        self.state = read(task / "state.json")
        self.runtime = "tui" if self.state["runtime"] == "tui" else "desktop"
        self.incidents = read(task / "incidents.json", [])
        self.last = {}
        self.output = {}
        self.processes = {}
        self.health = read(task / "health.json", {})
        self.stream = Events(task.name) if self.runtime == "desktop" else None
        self.poll = None
        self.account = read(HOME / "account.json", {})
        self.tick = 0
        self.recorded = False

    def alert(self, role, kind, now, pool=None):
        for i in reversed(self.incidents):
            if (i["role"], i["kind"], i.get("pool")) == (role, kind, pool):
                if not i.get("resolved") or now-i["at"] < 300:
                    i.pop("resolved", None)
                    i["seen"] = now
                    return
                break
        item = dict(id=uuid.uuid4().hex, at=now, role=role, kind=kind, pool=pool, seen=now)
        self.incidents.append(item)
        event(self.task, "incident", **item)
        if self.runtime == "tui":
            command("herdr", "notification", "show", "Herdr Team", "--body", role + " " + kind, timeout=2)

    def sample(self, pool):
        task = self.task
        flow = read(task / "workflow.json", {})
        agents = self.state["agents"]
        active = {r["role"]: r for r in flow.get("runs", []) if not r.get("end")}
        now = time.time()
        recovery = (task / "recovery.enabled").exists() and self.tick > 0
        if self.poll and self.poll.done():
            if not self.poll.exception():
                self.account = self.poll.result()
            self.poll = None
        if not self.poll and now >= self.account.get("next", 0):
            self.poll = pool.submit(account, now)
        pools = self.account.get("pools", {}).copy()
        checks = {k: pool.submit(live, self.runtime, a["name"]) for k, a in agents.items()}
        metrics, hints, sessions, terminals = {}, {}, {}, {}
        for role, a in agents.items():
            current = checks[role].result()
            if not current["id"] or current["id"] != (a.get("pane_id") or a.get("id")):
                current = dict(status="offline", id=None)
            terminals[role] = current
            session = current.get("session") or a.get("session")
            try:
                m = tm.collect(task, role, session, self.state["started"])
                if a.get("session") and session != a["session"]:
                    m = {"error": "session-mismatch"}
            except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
                m = {"error": "collector-failed"}
            sid = m.pop("sid", None)
            if sid and sid in sessions:
                metrics[sessions[sid]] = {"error": "duplicate-session", "status": "blocked"}
                m = {"error": "duplicate-session"}
            if sid:
                sessions[sid] = role
                m["session_key"] = digest(sid.encode())
            metrics[role] = m
            m["status"] = current["status"]
            if role == "claude" and m.get("gateway_models") and m["gateway_models"] != ["deepseek-v4.1-flash"]:
                self.alert(role, "verify_model_route", now)
            run = active.get(role)
            if run and recovery:
                run = reconcile(task, run["id"], current)
                if run.get("end"):
                    event(task, "resume-complete", id=run["id"])
                    run = None
            if run or current["status"] in ("running", "working"):
                report = task / run["file"] if run else None
                if self.tick % 6 == 0:
                    self.output[role] = activity(self.runtime, a["name"])
                    self.processes[role] = foreground(self.runtime, current)
                signal = (self.processes.get(role), current.get("revision"), current.get("seq"), m.get("total"),
                          self.output.get(role), report.stat().st_mtime_ns if report and report.exists() else None)
                if self.last.get(role, (None,))[0] != signal:
                    self.last[role] = (signal, now)
                elapsed = now-self.last[role][1]
                kind = stall(elapsed)
                m["quiet_s"] = int(elapsed)
                if kind:
                    self.alert(role, kind, now)
                    if kind == "diagnose":
                        m["diagnosis"] = dict(terminal_present=bool(current["id"]),
                                              report_present=bool(report and report.is_file()),
                                              output_observed=bool(self.output.get(role)),
                                              suggestion="check long tools or escalate to Codex")
                if run and (run["status"] == "missing_or_invalid" or current["status"] in ("idle", "done")
                            and current.get("seq", 0) > run["seq"] and elapsed >= 10):
                    self.alert(role, "missing_or_invalid", now)
            else:
                self.last.pop(role, None)
            if m["status"] in ("blocked", "offline"):
                self.alert(role, m["status"], now)
            level = threshold(m.get("context"), (92, 90, 85, 75))
            if level:
                self.alert(role, f"context_{level}", now)
            remaining = list(flow.get("next", []))
            if run and run["stage"] in remaining:
                remaining.remove(run["stage"])
            hints[role] = hint(self.health.get("agents", {}).get(role, {}), m, len(remaining))
        for role, m in metrics.items():
            level = threshold(m.get("context"), (92, 90, 85, 75))
            op = context_guard.latest(flow, role)
            if level:
                hints[role] = {75: "checkpoint", 85: "handoff", 90: "compact", 92: "hold"}[level]
            if level or role in flow.get("holds", {}) or op.get("status") in ("pending", "confirm"):
                op = context_guard.observe(task, role, terminals[role], m)
                if op and op["status"] == "confirm":
                    self.alert(role, "confirm_compaction", now)
                    hints[role] = "confirm before retry or switch"
        for m in metrics.values():
            for key, row in m.pop("pools", {}).items():
                if row["at"] > pools.get(key, {}).get("at", 0):
                    pools[key] = row
        for key, row in pools.items():
            row["stale"] = now-row["at"] > 300 or bool(row.get("reset") and now >= row["reset"])
            level = threshold(row["left"], (5, 10, 20), True)
            if level and not row["stale"]:
                self.alert("codex" if key.startswith("codex") else "claude" if key.startswith("claude") else "neon",
                           f"quota_{level}", now, key)
        if self.stream and self.stream.reconnects > self.health.get("reconnects", 0):
            event(task, "reconnect", attempt=self.stream.reconnects)
        if self.stream and self.stream.status == "disconnected":
            self.alert("neon", "event_disconnect", now)
        for i in self.incidents:
            if not i.get("resolved") and i["seen"] < now:
                i["resolved"] = now
                event(task, "recovered", id=i["id"])
        save(task / "incidents.json", self.incidents)
        self.health = dict(at=now, pid=os.getpid(), agents=metrics, pools=pools, hints=hints,
                           recovery=recovery, quota_failures=self.account.get("fails", 0),
                           events=self.stream.status if self.stream else "hook-poll",
                           reconnects=self.stream.reconnects if self.stream else 0)
        save(task / "health.json", self.health)
        if self.tick % 10 == 0 or flow.get("completed") and not self.recorded:
            record(task, flow, metrics)
            self.recorded = bool(flow.get("completed"))
        self.tick += 1

    def run(self):
        stop = self.task / "stop.monitor"
        with contextlib.closing(sqlite3.connect(self.task / "watch.lock", timeout=0)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            stop.unlink(missing_ok=True)
            if self.stream:
                self.stream.start()
            offline = 0
            try:
                with ThreadPoolExecutor(max_workers=6) as pool:
                    while not stop.exists():
                        before = time.monotonic()
                        try:
                            self.sample(pool)
                            offline = offline + 1 if all(m.get("status") == "offline" for m in self.health["agents"].values()) else 0
                            if offline >= 30:
                                break
                        except Exception as exc:
                            event(self.task, "sample-error", error=type(exc).__name__)
                        delay = max(.2, 2 - (time.monotonic()-before))
                        if self.stream:
                            self.stream.changed.wait(delay)
                            self.stream.changed.clear()
                            time.sleep(.1)
                        else:
                            time.sleep(delay)
            finally:
                if self.stream:
                    self.stream.close()
                event(self.task, "watch-stopped")
