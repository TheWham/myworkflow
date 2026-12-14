"""Session-scoped numeric metrics. Raw status and transcript payloads never enter the journal."""
import contextlib
import datetime as dt
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
import tomllib
import base64

from team_core import HOME, digest, read, save
from team_skills import session_settings

CLAUDE = Path(os.getenv("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
AGY = Path.home() / ".gemini/antigravity-cli"
CODEX = Path(os.getenv("CODEX_HOME", Path.home() / ".codex"))
GATEWAY = Path.home() / ".cc-switch/cc-switch.db"


def valid(s):
    return isinstance(s, str) and bool(re.fullmatch(r"[a-fA-F0-9-]{32,36}", s))


def epoch(value):
    if isinstance(value, (float, int)):
        return value
    try:
        return dt.datetime.fromisoformat(value).timestamp()
    except (ValueError, TypeError):
        return None


def quotas(obj, provider):
    pools = {}
    for key, row in (obj or {}).items():
        if not isinstance(row, dict) or not re.fullmatch(r"[\w.-]{1,48}", key):
            continue
        if "remaining_fraction" in row:
            left = row["remaining_fraction"] * 100
        elif row.get("used_percent") is not None:
            left = 100 - row["used_percent"]
        elif row.get("used_percentage") is not None:
            left = 100 - row["used_percentage"]
        else:
            continue
        pools[f"{provider}/{key}"] = dict(left=round(left, 3), at=time.time(),
                                          reset=epoch(row.get("reset_time") or row.get("resets_at")))
    return pools


def codex_default():
    try:
        with (CODEX / "config.toml").open("rb") as stream:
            model = tomllib.load(stream).get("model")
        if isinstance(model, str) and re.fullmatch(r"[\w./-]{1,80}", model):
            return model
    except (OSError, ValueError):
        pass


def codex_windows(rates, stamp):
    pool = rates.get("limit_id") or "default"
    if not isinstance(pool, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,48}", pool):
        return {}
    values = quotas(rates, "codex/" + pool)
    for key, row in values.items():
        window = rates[key.rsplit("/", 1)[1]]
        row.update(at=stamp, minutes=window.get("window_minutes"))
    return values


def recent_codex_windows(now):
    # Read only bounded tails. Never import another session's tokens, model or costs.
    best = {}
    newest = 0
    root = CODEX / "sessions"
    today = dt.date.fromtimestamp(now)
    paths = []
    for days in range(8):
        directory = root / (today - dt.timedelta(days=days)).strftime("%Y/%m/%d")
        for path in directory.glob("rollout-*.jsonl"):
            try:
                paths.append((path.stat().st_mtime, path))
            except OSError:
                continue
    for modified, path in sorted(paths, reverse=True)[:8]:
        if modified < newest:
            break
        try:
            with path.open("rb") as stream:
                stream.seek(max(0, os.fstat(stream.fileno()).st_size - 1024 * 1024))
                lines = stream.read(1024 * 1024).split(b"\n")[:-1]
        except OSError:
            continue
        for line in reversed(lines):
            if b'"rate_limits"' not in line or b'"token_count"' not in line:
                continue
            try:
                obj = json.loads(line)
                payload = obj["payload"]
                rates = payload.get("rate_limits") or {}
                stamp = epoch(obj.get("timestamp"))
                if (obj.get("type") != "event_msg" or payload.get("type") != "token_count"
                        or rates.get("limit_id") not in ("codex", None, "default")
                        or not stamp or not newest < stamp <= now + 60):
                    continue
                windows = codex_windows(rates, stamp)
                if windows:
                    newest, best = stamp, windows
                    break
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    return best


def counts(usage, codex=False):
    # Codex input includes cached tokens, output already includes reasoning.
    cache = usage.get("cached_input_tokens" if codex else "cache_read_input_tokens") or 0
    write = usage.get("cache_write_input_tokens" if codex else "cache_creation_input_tokens") or 0
    inp = usage.get("input_tokens") or 0
    return [inp if codex else inp + cache + write, usage.get("output_tokens") or 0, cache, write]


def add(m, row):
    m["last"] = row
    m["total"] = [a + b for a, b in zip(m.get("total", [0]*4), row)]
    m["at"] = time.time()


def status_command(task, role):
    script = str(Path(__file__).resolve())
    encoded = base64.urlsafe_b64encode(str(task).encode()).decode()
    if role == "claude":
        return f'python "{script}" {role} {encoded}'
    # AGY splits command strings on whitespace and passes quotes literally.
    if not any(c.isspace() for c in script):
        return f"python {script} {role} {encoded}"
    escaped = script.replace("'", "''")
    command = f"& python '{escaped}' {role} {encoded}; exit $LASTEXITCODE"
    payload = base64.b64encode(command.encode("utf-16le")).decode()
    return f"powershell.exe -NoProfile -NonInteractive -EncodedCommand {payload}"


def settings(task, monitor=True):
    # Only the trusted user-level command is chained, never a project-defined shell command.
    for role in ("neon", "hydrogen", "claude"):
        base = CLAUDE if role == "claude" else AGY
        line = read(base / "settings.json", {}).get("statusLine", {}).copy()
        line.update(type="command", command=status_command(task, role))
        config = session_settings(role)
        if monitor:
            config["statusLine"] = line
        save(task / (role + ".settings.json"), config)


def statusline(task, role, raw):
    obj = json.loads(raw)
    sid = obj.get("session_id")
    if not valid(sid):
        return
    path = task / (role + ".metrics.json")
    m = read(path, {})
    if m.get("sid", sid) != sid:
        return
    ctx = obj.get("context_window") or {}
    agy = role != "claude"
    m.update(sid=sid, context=ctx.get("used_percentage"), size=ctx.get("context_window_size"),
             at=time.time(), pools=quotas(obj.get("quota") if agy else obj.get("rate_limits"),
                                         "agy" if agy else "claude"))
    usage = ctx.get("current_usage")
    if usage:
        row = counts(usage)
        mark = [ctx.get("total_input_tokens"), ctx.get("total_output_tokens"), row]
        if agy and m.get("mark") != mark:
            add(m, row)
            m["mark"] = mark
        m["last"] = row
    if not agy:
        transcript = Path(obj.get("transcript_path") or ".").resolve()
        if transcript.name == sid + ".jsonl" and transcript.is_relative_to(CLAUDE.resolve()):
            m["transcript"] = str(transcript)
    save(path, m)
    original = read((AGY if agy else CLAUDE) / "settings.json", {}).get("statusLine") or {}
    if original.get("command"):
        try:
            subprocess.run(original["command"], shell=True, input=raw, timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            pass
    print(f" {role} ctx {percent(m.get('context'))} cache {ratio(m.get('last'))}", flush=True)


def percent(x):
    return "?" if x is None else f"{x:.1f}%"


def ratio(row):
    return percent(100 * row[2] / row[0] if row and row[0] else None)


def price(m, model, stamp, row):
    rates = read(HOME / "rates.json", [])
    matches = [r for r in rates if r.get("model") == model and r.get("verified") is True
               and r.get("version") and stamp and epoch(r.get("from")) and epoch(r.get("until"))
               and epoch(r["from"]) <= stamp < epoch(r["until"])]
    if len(matches) != 1:
        m["unpriced"] = True
        return
    rate = matches[0]
    inp, out, cached, write = row
    m["estimate"] = m.get("estimate", 0) + sum(
        x * rate[k] for x, k in zip([inp-cached-write, out, cached, write],
                                     ["input", "output", "read", "write"])) / 1e6
    m["rate_version"] = rate["version"]


def consume(m, obj, codex):
    if codex:
        payload = obj.get("payload") or {}
        if obj.get("type") == "turn_context":
            model = payload.get("model")
            if isinstance(model, str) and re.fullmatch(r"[\w./-]{1,80}", model):
                m["model"] = model
                if model != "gpt-6.3-astra":
                    m["mixed_model"] = True
            return
        if payload.get("type") != "token_count":
            return
        if payload.get("rate_limits"):
            values = codex_windows(payload["rate_limits"], epoch(obj.get("timestamp")) or time.time())
            m.setdefault("pools", {}).update(values)
        info = payload.get("info") or {}
        if info.get("total_token_usage"):
            m["total"] = counts(info["total_token_usage"], True)
            m["at"] = epoch(obj.get("timestamp")) or time.time()
        if info.get("last_token_usage"):
            m["last"] = counts(info["last_token_usage"], True)
            m["size"] = info.get("model_context_window")
            if m["size"]:
                m["context"] = 100 * sum(m["last"][:2]) / m["size"]
    elif obj.get("type") == "assistant" and obj.get("sessionId") == m["sid"] and not obj.get("isSidechain"):
        msg = obj.get("message", {})
        req = obj.get("requestId") or msg.get("id")
        if not req or not msg.get("usage"):
            return
        key = digest(req.encode())
        if key in m.setdefault("requests", {}):
            return
        m["requests"][key] = True
        row = counts(msg["usage"])
        add(m, row)
        stamp = epoch(obj.get("timestamp"))
        m["at"] = stamp or time.time()
        price(m, msg.get("model"), stamp, row)


def tail(path, m, codex):
    # Check identity, size and previous block to detect rename and copy-truncate.
    with path.open("rb") as f:
        stat = os.fstat(f.fileno())
        offset = m.get("offset", 0)
        f.seek(max(0, offset - 128))
        if (stat.st_ino != m.get("inode") or stat.st_size < offset or
                digest(f.read(min(128, offset))) != m.get("anchor")):
            offset = 0
        f.seek(offset)
        while line := f.readline():
            if not line.endswith(b"\n"):
                break
            try:
                entry = json.loads(line)
                if isinstance(entry, dict):
                    consume(m, entry, codex)
            except (TypeError, ValueError, AttributeError):
                m["parse_errors"] = m.get("parse_errors", 0) + 1
            offset = f.tell()
        f.seek(max(0, offset - 128))
        m.update(offset=offset, inode=stat.st_ino, anchor=digest(f.read(min(128, offset))))


def collect(task, role, session, start):
    line = read(task / (role + ".metrics.json"), {})
    sid = session or line.get("sid")
    if role == "codex" and not sid and (task / "codex.id").is_file():
        sid = (task / "codex.id").read_text("utf-8-sig").strip()
    if not valid(sid) or line.get("sid", sid) != sid:
        return {"error": "session-unbound"}
    if role in ("neon", "hydrogen"):
        return line or {"sid": sid, "error": "await-statusline"}
    cursor = task / (role + ".cursor.json")
    m = read(cursor, {"sid": sid})
    if sid != m["sid"]:
        return {"error": "session-changed"}
    codex = role == "codex"
    root = CODEX / "sessions" if codex else CLAUDE / "projects"
    path = Path(m.get("path") or line.get("transcript") or ".")
    if not path.is_file() and time.time() >= m.get("retry", 0):
        hits = list(root.rglob(("*-" if codex else "") + sid + ".jsonl"))
        if len(hits) == 1:
            path = hits[0]
        m["retry"] = time.time() + 30
    if path.is_file() and path.resolve().is_relative_to(root.resolve()) and path.name.endswith(sid + ".jsonl"):
        m["path"] = str(path)
        tail(path, m, codex)
    save(cursor, m)
    out = {k: v for k, v in m.items() if k not in ("path", "requests", "anchor")}
    if codex and GATEWAY.is_file():
        try:
            with contextlib.closing(sqlite3.connect(GATEWAY.as_uri() + "?mode=ro", uri=True, timeout=.3)) as db:
                count, paid, amount = db.execute(
                    "SELECT count(*), sum(CAST(total_cost_usd AS REAL)>0), sum(total_cost_usd) "
                    "FROM proxy_request_logs WHERE app_type='codex' AND session_id=? "
                    "AND created_at>=? AND status_code BETWEEN 200 AND 299", (sid, int(start))).fetchone()
            if count and count == paid:
                out.update(cost=amount, billing="actual")
            elif paid:
                out["partial_usd"] = amount
        except sqlite3.Error:
            out["gateway"] = "unavailable"
    if not codex:
        out.update({k: v for k, v in line.items() if k in ("context", "size", "pools")})
        out["context_at"] = line.get("at")
        if "estimate" in m and not m.get("unpriced"):
            out.update(cost=m["estimate"], billing="estimated")
        try:
            out.update(gateway(m, start))
        except sqlite3.Error:
            out["gateway"] = "unavailable"
    if not m.get("path"):
        out["error"] = "await-transcript"
    return out


def gateway(m, start):
    if not GATEWAY.is_file():
        return {"gateway": "unavailable"}
    known = m.get("requests", {})
    matched, other, cost, latency, cached, paid = set(), 0, 0, 0, 0, 0
    other_cost = exact_sessions = 0
    with contextlib.closing(sqlite3.connect(GATEWAY.as_uri() + "?mode=ro", uri=True, timeout=.3)) as db:
        models = set()
        for req, sid, usd, ms, cache, model in db.execute(
                "SELECT request_id, session_id, total_cost_usd, latency_ms, cache_read_tokens, model "
                "FROM proxy_request_logs WHERE app_type IN ('claude','claude-desktop') AND status_code BETWEEN 200 AND 299 "
                "AND created_at>=?", (int(start),)):
            key = digest(req.encode())
            if sid == m["sid"] or key in known:
                matched.add(key)
                exact_sessions += int(sid == m["sid"])
                if re.fullmatch(r"[a-zA-Z0-9._/-]{1,80}", model or ""):
                    models.add(model)
                latency += ms
                cached += cache
                if float(usd or 0) > 0:
                    paid += 1
                    cost += float(usd)
            else:
                other += 1
                other_cost += float(usd or 0)
    out = dict(unassigned=other, unassigned_positive_usd=other_cost, matched=len(matched))
    if matched:
        out.update(gateway_models=sorted(models), latency_ms=round(latency / len(matched)), gateway_cache=cached)
        if paid == len(matched) and (set(known) <= matched or len(known) == len(matched) and exact_sessions == len(matched)):
            out.update(cost=cost, billing="actual")
        elif paid:
            out["partial_usd"] = cost
    return out


if __name__ == "__main__":
    statusline(Path(base64.urlsafe_b64decode(sys.argv[2]).decode()), sys.argv[1], sys.stdin.buffer.read())
