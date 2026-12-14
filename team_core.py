"""Local task journal and read-only Herdr adapters."""
import contextlib
import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3
import subprocess
import time
import uuid

HOME = Path(os.getenv("HERDR_TEAM_HOME", Path.home() / ".herdr-team"))
ROLES = ("neon", "hydrogen", "codex", "claude")
FINISHED = ("idle", "done")


def read(path, default=None):
    try:
        return json.loads(path.read_text("utf-8-sig"))
    except (OSError, ValueError):
        return default


def save(path, data):
    tmp = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    os.replace(tmp, path)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def event(task, event_name, **fields):
    with (task / "events.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(dict(time=time.time(), event=event_name, **fields)) + "\n")


@contextlib.contextmanager
def journal(task):
    # SQLite's process lock is released even after a hard crash.
    with contextlib.closing(sqlite3.connect(task / "scheduler.lock", timeout=10)) as db:
        db.execute("BEGIN IMMEDIATE")
        path = task / "workflow.json"
        flow = json.loads(path.read_text("utf-8-sig")) if path.exists() else dict(
            version="2.1", runs=[], fixes=0, discussions=0, slice=1, mode="Legacy",
            next=[], started=time.time(), human_seconds=0)
        yield flow
        save(path, flow)


def command(*args, timeout=5):
    try:
        p = subprocess.run(args, capture_output=True, timeout=timeout, encoding="utf-8",
                           errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        data = json.loads(p.stdout)
        if p.returncode == 0 and isinstance(data, dict) and not data.get("error"):
            return data
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return {}


def startup_dialog(runtime, agent):
    args = (["hc", "read", agent] if runtime == "desktop" else
            ["herdr", "agent", "read", agent, "--source", "visible", "--lines", "40"])
    try:
        raw = subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=3,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return not raw.strip() or bool(re.search(
            rb"select\s+login\s+method|continue with google|use enterprise sso|trust this folder\?|yes, i trust this folder",
            raw[-3000:], re.I))
    except (OSError, subprocess.SubprocessError):
        return True


def live(runtime, agent):
    if runtime == "tui":
        a = command("herdr", "agent", "get", agent).get("result", {}).get("agent", {})
        status = a.get("agent_status", "unknown")
        if a and not a.get("agent_session") and not a.get("completion_seq") and startup_dialog(runtime, agent):
            status = "blocked"
        return dict(status=status, seq=a.get("completion_seq") or 0,
                    id=a.get("pane_id"), session=(a.get("agent_session") or {}).get("value"),
                    revision=a.get("revision"))
    a = command("hc", "get", agent, "--json")
    status = a.get("status") or {}
    if not status and a and not a.get("turn") and startup_dialog(runtime, agent):
        status = {"state": "blocked"}
    return dict(status=status.get("state", "unknown") if a.get("state") == "live" else "offline",
                id=a.get("address"), seq=a.get("turn"), revision=a.get("status_ms"),
                pid=(a.get("foreground") or {}).get("pid"))


def snapshot(cwd):
    """Fingerprint tracked and non-ignored untracked content including dirty worktrees."""
    git = ["git", "-C", str(cwd)]
    paths = subprocess.check_output(git + ["ls-files", "-co", "--exclude-standard", "-z"],
                                    stderr=subprocess.DEVNULL).split(b"\0")
    h = hashlib.sha256()
    for raw in sorted(set(paths)):
        if not raw or raw.startswith(b".herdr-flow/"):
            continue
        file = cwd / raw.decode("utf-8")
        h.update(raw + b"\0")
        if file.is_symlink():
            h.update(os.fsencode(os.readlink(file)))
        elif file.is_file():
            with file.open("rb") as f:
                h.update(hashlib.file_digest(f, "sha256").digest())
        elif file.exists():
            raise ValueError("unsupported snapshot entry")
        else:
            h.update(b"deleted")
    return h.hexdigest()
