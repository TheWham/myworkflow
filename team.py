"""PowerShell bridge and on-demand local terminal views."""
import contextlib
import datetime as dt
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import time

from scheduler import dispatch, update
import context_guard
import diagrams
import team_skills
import telemetry as tm
from team_core import FINISHED, HOME, ROLES, live, event, journal, read, save, snapshot, startup_dialog
from watchdog import QUOTA_FAILURE_LIMIT, Watch, account, database

SHANGHAI = dt.timezone(dt.timedelta(hours=8), "Asia/Shanghai")


def locate(o):
    root = Path(o.get("ProjectPath", ".")).resolve() / ".herdr-flow"
    if o.get("TaskId"):
        task = root / o["TaskId"]
        if task.resolve().parent != root or not (task / "state.json").exists():
            raise ValueError("unknown task")
        return task
    paths = list(root.glob("*/state.json"))
    if not paths and "ProjectPath" not in o:
        paths = [Path(p) / "state.json" for p in read(HOME / "recent.json", [])]
        paths = [p for p in paths if p.exists()]
    if not paths:
        raise ValueError("specify -ProjectPath and -TaskId")
    return max(paths, key=lambda p: p.stat().st_mtime).parent


def history(o):
    with contextlib.closing(database()) as db, db:
        print("task             mode finished(Shanghai) seconds first USD billing input cached repairs human_s advisor_USD valid")
        for row in db.execute("SELECT * FROM tasks ORDER BY finished DESC LIMIT 50"):
            print(row[0], row[1], local(row[2]), *["?" if x is None else round(x, 5) if isinstance(x, float) else x for x in row[3:]])
            if row[5] is None:
                for role, amount, billing in db.execute("SELECT role, amount, billing FROM costs WHERE task=?", (row[0],)):
                    print(f"  partial {role} {billing} USD {amount:.6f}")
        proposals = {}
        for mode, count, rate, secs, spent, priced, cache, fixes, human in db.execute("""
            SELECT mode,count(*),avg(first_pass),avg(seconds),avg(cost),count(cost),
                   100.0*sum(cached)/nullif(sum(inputs),0),avg(repairs),avg(human)
            FROM tasks WHERE valid=1 GROUP BY mode"""):
            print(f"{mode} n={count} first={rate:.0%} avg={secs:.0f}s avgUSD={spent if priced else '?'} "
                  f"priced={priced} cache={tm.percent(cache)} repairs={fixes:.2f} human={human:.0f}s")
            if count >= 20:
                action = "add-independent-review" if rate < .8 else "retain-routing"
                key = mode + "-" + action
                proposals[key] = True
                print("Proposal", key)
        if o.get("Policy"):
            key = o.get("Proposal")
            last = db.execute("SELECT action FROM decisions WHERE proposal=? ORDER BY at DESC LIMIT 1", (key,)).fetchone()
            if (o["Policy"].lower() == "approve" and key in proposals) or (
                    o["Policy"].lower() == "rollback" and last == ("approve",)):
                db.execute("INSERT INTO decisions VALUES (?,?,?)", (time.time(), key, o["Policy"].lower()))
            else:
                raise ValueError("invalid proposal")
        for stamp, key, action in db.execute("SELECT * FROM decisions ORDER BY at DESC LIMIT 10"):
            print(local(stamp), key, action)


def local(stamp):
    return dt.datetime.fromtimestamp(stamp, SHANGHAI).strftime("%m-%d %H:%M:%S")


def account_pools(h, now):
    pools = dict(h.get("pools", {}))
    recent = tm.recent_codex_windows(now)
    keys = [k for k in pools if k.startswith(("codex/codex/", "codex/default/"))]
    if recent and max(r["at"] for r in recent.values()) >= max((pools[k]["at"] for k in keys), default=0):
        for key in keys:
            pools.pop(key)
        pools.update(recent)
    for key, row in pools.items():
        if key.startswith(("codex/", "agy/")):
            pools[key] = dict(row, stale=now - row.get("at", 0) > 300 or bool(row.get("reset") and now >= row["reset"]))
    return pools


def pool_label(key, row):
    if key.startswith(("codex/codex/", "codex/default/")):
        window = {300: "5h", 10080: "weekly"}.get(row.get("minutes"), key.split("/")[-1])
        return "codex-" + window
    return key


def model_label(role, m, agents=None):
    if m.get("gateway_models"):
        return ", ".join(m["gateway_models"]), "网关"
    if m.get("model"):
        return m["model"], "会话"
    if role == "codex":
        return tm.codex_default() or "-", "默认配置"
    if role in ("neon", "hydrogen"):
        return (agents or {}).get(role, {}).get("model") or "-", "启动配置"
    return "deepseek-v4.1-flash", "目标"


def api_reference(model, m):
    # Standard USD per million, 2026-12-14. Display only, never enter the billing ledger.
    # developers.openai.com/api/docs/models/gpt-6.3-astra and api-docs.deepseek.com/quick_start/pricing
    if not m.get("total") or m.get("mixed_model"):
        return None
    inp, out, cached, write = m["total"]
    fresh = inp - cached - write
    if min(fresh, out, cached, write) < 0:
        return None
    # https://aistudio.google.com/docs/pricing (standard, implicit cache)
    base = model.lower().split(" (")[0].replace(" ", "-")
    if base in ("gemini-4-neon", "gemini-4-hydrogen"):
        scale = 1 if base == "gemini-4-neon" else .5
        low = high = ((inp - cached) * 3 + cached * .15 + out * 15) * scale
    elif model == "gpt-6.3-astra":
        low = fresh * 8 + cached * .4 + write * 10 + out * 40
        # Cumulative usage cannot identify long requests or cache retention.
        high = fresh * 16 + cached * .8 + write * 40 + out * 60 if inp > 272000 else low + write * 10
    elif model in ("deepseek-v4.1-flash", "deepseek-flash", "deepseek-v4.1-flash-1017"):
        low = (fresh + write) * .15 + cached * .003 + out * .6
        high = low * 2
    else:
        return None
    return low / 1e6, high / 1e6


def display_usd(model, m):
    cost = m.get("cost")
    if isinstance(cost, (int, float)):
        if m.get("billing") == "actual":
            return f"${cost:.4f}", "网关实记"
        return f"~${cost:.4f}", "估算"
    reference = api_reference(model, m)
    if reference:
        low, high = reference
        amount = f"~${low:.4f}"
        if high != low:
            amount += f"–{high:.4f}"
        return amount, "API 参考"
    if m.get("partial_usd"):
        return f"${m['partial_usd']:.4f}+", "部分记录"
    return "-", "暂无计价" if m.get("total") else "暂无用量"


def monitor(task, o, h, flow, now):
    color = sys.stdout.isatty() and not os.getenv("NO_COLOR") and os.getenv("TERM") != "dumb"
    width = shutil.get_terminal_size().columns

    def paint(value, code):
        return f"\033[{code}m{value}\033[0m" if color else str(value)

    def section(title):
        print()
        print(paint(title, "1;36"))

    def percent(value):
        return tm.percent(value).replace("?", "-")

    live_watch = now - h.get("at", 0) <= 10
    print(paint("HERDR", "1;36"), task.parent.parent.name, "/", task.name)
    print(local(now), "上海时间  ", paint("采集正常", 32) if live_watch else paint("采集停止或过期", 31),
          "自动续等" if h.get("recovery") else "仅观察",
          "自动压缩开启" if flow.get("auto_compact", True) else "自动压缩关闭")
    pending = ", ".join(flow.get("next") or [])
    status = (paint("等待批准", 33) if flow.get("waiting_since") else
              paint("已完成", 32) if flow.get("completed") else
              "已批准" if flow.get("approved") else "待命" if not pending else "未批准")
    print("模式", flow.get("mode", "-"), " | ", status,
          " |  下一步 " + pending if pending else "",
          f" |  已验证 {len(flow.get('verified', []))}/{len(flow['tickets'])}" if flow.get("tickets") else "")
    if flow.get("diagrams"):
        print("图纸", ", ".join(flow["diagrams"]), "  设计", "完成" if flow.get("design") else "待生成",
              "  定稿", "完成" if flow.get("final") else "待生成")

    section("团队状态")
    compact = width < 80
    print("  角色       状态      上下文" + ("" if compact else "     输入 / 输出    缓存(最近/累计)   USD"))
    notes = []
    models = []
    waiting = {}
    agents = read(task / "state.json", {}).get("agents", {})
    for role in ROLES:
        if o.get("Agent") and role != o["Agent"]:
            continue
        m = h.get("agents", {}).get(role, {})
        state = m.get("status", "-")
        tone = {"idle": 32, "working": 36, "blocked": 31, "offline": 31, "done": 32}.get(state, 33)
        ctx = m.get("context")
        level = ctx or 0
        total = m.get("total")
        tokens = [f"{n:,}" if n is not None else "-" for n in total[:2]] if total else ["-", "-"]
        cache = [tm.ratio(row).replace("?", "-") for row in (m.get("last"), total)]
        model, source = model_label(role, m, agents)
        usd, billing = display_usd(model, m)
        detail = f"  {role:<8} {model}  ({source})  {billing}"
        if m.get("partial_usd") and billing != "部分记录":
            detail += f"  网关部分记录 ${m['partial_usd']:.4f}"
        models.append(detail)
        print(f"  {role:10} {paint(f'{state:9}', tone)} " +
              paint(f"{percent(ctx):>6}", 31 if level >= 90 else 33 if level >= 75 else 39), end="")
        if compact:
            print()
            if total or usd != "-":
                print(f"    输入/输出 {'/'.join(tokens)}  缓存 {'/'.join(cache)}  USD {usd}")
        else:
            print(f" {tokens[0]:>8} / {tokens[1]:<7} {cache[0]:>6}/{cache[1]:<6}  {usd}")
        error = m.get("error")
        if error in ("session-unbound", "await-transcript"):
            label = "等待会话绑定" if error == "session-unbound" else "等待会话记录"
            waiting.setdefault(label, []).append(role)
        elif error:
            notes.append(f"{role}  {error}")
        if m.get("at") and now - m["at"] > 300:
            notes.append(f"{role}  指标超过 5 分钟未更新")
        hint = h.get("hints", {}).get(role)
        if hint and hint != "retain":
            notes.append(f"{role}  {hint}")
        if role in flow.get("holds", {}):
            notes.append(f"{role}  已暂停派发")
        op = context_guard.latest(flow, role)
        if op:
            notes.append(f"{role}  压缩 {op['status']} {op.get('reason', '')}")
        if m.get("unassigned"):
            print(f"  网关未归属 {m['unassigned']} 条，已知正额 ${m['unassigned_positive_usd']:.4f}（未计入本任务）")
        if o.get("Agent"):
            print("  计费", m.get("billing", "unknown"), "  采集源", h.get("events", "-"))
    for label, roles in waiting.items():
        print("  " + label + "  " + ", ".join(roles))

    if models:
        section("模型与费用  ·  API 参考价不计入账单")
        for detail in models:
            print(detail)
    pools = account_pools(h, now)
    if pools:
        section("账户额度          剩余" + ("     " if compact else "                    ") + "重置时间")
        for key, row in sorted(pools.items(), key=lambda item: (not item[0].startswith("codex/"), "gemini" not in item[0], item[0])):
            label = pool_label(key, row).removeprefix("agy/")
            left, reset = row.get("left"), row.get("reset")
            filled = min(12, max(0, round((left or 0) * 12 / 100)))
            bar = "" if compact else " " * 15 if left is None else " [" + "━" * filled + "·" * (12 - filled) + "]"
            tone = 33 if row.get("stale") or left is None else 31 if left <= 10 else 33 if left <= 25 else 32
            print(f"  {label:<15}", paint(f"{percent(left):>6}" + bar, tone),
                  " ", local(reset) if reset else "-", "过期" if row.get("stale") else "")
    if not any(k.startswith("codex/") for k in pools):
        notes.append("Codex 暂无本地额度快照")
    if h.get("quota_failures"):
        notes.append(f"AGY 额度连续查询失败 {h['quota_failures']} 次，仅显示缓存")
        if h["quota_failures"] >= QUOTA_FAILURE_LIMIT:
            notes.append("AGY 额度查询已暂停，使用 -RefreshQuota 手动重试")
    if h.get("reconnects"):
        notes.append(f"监听重连 {h['reconnects']} 次")
    for stage, key in (("DESIGN", "design"), ("CALIBRATE", "final")):
        if flow.get(key):
            latest = next((r for r in reversed(flow.get("runs", []))
                           if r["stage"] == stage and r.get("ok")), {})
            notes.extend(f"{stage}  {w}" for w in latest.get("warnings", []))
    for entry in read(task / "incidents.json", []):
        if not entry.get("resolved"):
            notes.append(f"{entry['role']}  {entry['kind']}  {entry['id']}")
    if notes:
        print()
        for note in notes:
            print(paint("! " + note, 33))
    if o.get("Watch"):
        print("\n每 2 秒刷新  ·  Ctrl+C 退出")


def panel(task, o):
    h = read(task / "health.json", {})
    cached = read(HOME / "account.json", {})
    if cached:
        h["quota_failures"] = cached.get("fails", 0)
        pools = h.setdefault("pools", {})
        for key, row in cached.get("pools", {}).items():
            if row.get("at", 0) >= pools.get(key, {}).get("at", 0):
                pools[key] = row
    flow = read(task / "workflow.json", {})
    now = time.time()
    if o.get("Monitor") and not any(o.get(k) for k in (
            "Workflow", "Report", "Tickets", "Diagrams", "Context", "CompactionHistory", "Health", "Incidents")):
        monitor(task, o, h, flow, now)
        return
    print(task, local(now), "Asia/Shanghai")
    overview = o.get("Monitor") or o.get("Workflow") or o.get("Report")
    if overview or o.get("Tickets"):
        print("tickets", len(flow.get("verified", [])), "/", len(flow.get("tickets", [])),
              "approved" if flow.get("approved") else "unapproved", "next", flow.get("next"))
        for t in flow.get("tickets", []):
            done = flow.get("verified", [])
            status = ("verified" if t["id"] in done else "blocked" if set(t["depends"])-set(done)
                      else "ready" if flow.get("approved") else "await approval")
            print(t["id"], status, t["risk"], t["size"], "depends", t["depends"],
                  "implement", t["executor"], "verify", t["verifier"])
    if overview or o.get("Diagrams"):
        print("diagrams", flow.get("diagrams") or "-", "design", bool(flow.get("design")),
              "final", bool(flow.get("final")))
        for stage, key in (("DESIGN", "design"), ("CALIBRATE", "final")):
            if not flow.get(key):
                continue
            latest = next((r for r in reversed(flow.get("runs", []))
                           if r["stage"] == stage and r.get("ok")), {})
            for warning in latest.get("warnings", []):
                print("!", stage, warning)
        if o.get("Diagrams"):
            for stage in ("DESIGN", "CALIBRATE"):
                for path in diagrams.sources(task, flow, stage):
                    if path.is_file():
                        print(path, "SVG" if path.with_suffix(".svg").is_file() else "source only")
            if o.get("Open"):
                os.startfile(str(diagrams.directory(task, "DESIGN").parent))
    if overview or o.get("Context") or o.get("CompactionHistory"):
        print("auto compact", flow.get("auto_compact", True), "watch",
              "STALE/OFF" if now-h.get("at", 0) > 10 else "live")
        if o.get("CompactionHistory"):
            for op in flow.get("compactions", []):
                if not o.get("Agent") or op["role"] == o["Agent"]:
                    print(local(op["sent"]), op["role"], "manual" if op["manual"] else "auto",
                          op["status"], op["before"], "->", op.get("after"), op.get("reason", ""))
        else:
            for role in ROLES:
                if o.get("Agent") and role != o["Agent"]:
                    continue
                op = context_guard.latest(flow, role)
                m = h.get("agents", {}).get(role, {})
                if o.get("Context") or op:
                    print(role, tm.percent(m.get("context")), h.get("hints", {}).get(role, ""),
                          op.get("status", "-"), op.get("reason", ""), m.get("error", ""),
                          "dispatch paused" if role in flow.get("holds", {}) else "")
                    if op.get("status") == "confirm":
                        print("Check terminal. Human confirmation required before retry, switch or restart.")
    if any(o.get(k) for k in ("Tickets", "Diagrams", "Context", "CompactionHistory")):
        return
    if o.get("Workflow") or o.get("Report"):
        print(flow.get("mode"), "pending", flow.get("next"), "human gate", bool(flow.get("waiting_since")),
              "fixes", flow.get("fixes"), "discussions", flow.get("discussions"))
        if flow.get("started"):
            waiting = now - flow["waiting_since"] if flow.get("waiting_since") else 0
            print("elapsed_s", round(flow.get("completed", now)-flow["started"]),
                  "approval_wait_s", round(flow["human_seconds"]+waiting))
        for r in flow.get("runs", []):
            print(r["id"], r["stage"], r.get("result") or r["status"], r["file"])
    if o.get("Incidents"):
        for i in read(task / "incidents.json", []):
            print(i["id"], local(i["at"]), i["role"], i["kind"], i.get("pool") or "",
                  "resolved " + local(i["resolved"]) if i.get("resolved") else "open")
    if o.get("Workflow"):
        for role, m in h.get("agents", {}).items():
            if m.get("status") in ("blocked", "offline"):
                print(role, m["status"])
    if o.get("Workflow") or o.get("Incidents"):
        return
    print("watch", "STALE/OFF" if now-h.get("at", 0) > 10 else "live",
          "recovery" if h.get("recovery") else "observe", h.get("events", "?"),
          "reconnects", h.get("reconnects", "?"), "agy usage failures", h.get("quota_failures", "?"))
    print("role       state       ctx     in/out             cache last/weighted   USD billing")
    agents = read(task / "state.json", {}).get("agents", {})
    for role in ROLES:
        if o.get("Agent") and o["Agent"].lower() != role:
            continue
        m = h.get("agents", {}).get(role, {})
        usd, billing = display_usd(model_label(role, m, agents)[0], m)
        tokens = "/".join(map(str, m["total"][:2])) if "total" in m else "?"
        print(f"{role:10} {m.get('status','?'):11} {tm.percent(m.get('context')):7} {tokens:18} "
              f"{tm.ratio(m.get('last')):7}/{tm.ratio(m.get('total')):9} "
              f"{usd} {billing}", m.get("error", ""),
              "stale" if m.get("at") and now-m["at"] > 300 else "", h.get("hints", {}).get(role, ""))
        if o.get("Agent") or o.get("Health"):
            print(json.dumps(m, ensure_ascii=False))
        elif "unassigned" in m:
            print("  gateway outside attribution", m["unassigned"], "known positive USD", m["unassigned_positive_usd"])
    for key, row in account_pools(h, now).items():
        reset = row.get("reset")
        print(pool_label(key, row), tm.percent(row["left"]), "left", "STALE" if row["stale"] else "",
              f"reset {local(reset)} in {dt.timedelta(seconds=max(0,int(reset-now)))}" if reset else "reset ?")
    for i in read(task / "incidents.json", []):
        if not i.get("resolved"):
            print("!", i["role"], i["kind"], i["id"])


def main(action):
    if action == "ready":
        runtime, name = sys.argv[2:4]
        current = live(runtime, name)
        if current["status"] not in FINISHED:
            return 1
        # TUI can report idle before the AGY login picker renders.
        if runtime == "tui" and not current.get("session") and sys.argv[4:] != ["True"]:
            time.sleep(1)
            if startup_dialog(runtime, name):
                return 1
            return int(live(runtime, name)["status"] not in FINISHED)
        return 0
    if action in ("init", "watch"):
        task = Path(sys.argv[2]).resolve()
        HOME.mkdir(exist_ok=True, parents=True)
        if action == "init":
            tm.settings(task, sys.argv[3:4] != ["True"])
            context_guard.reference(task, sys.argv[4] if len(sys.argv) > 4 else "")
            with journal(task):
                pass
            save(HOME / "recent.json", ([str(task)] + read(HOME / "recent.json", []))[:50])
        else:
            Watch(task).run()
        return 0
    o = json.load(sys.stdin)
    if action in ("wait", "dispatch"):
        result = dispatch(o["Runtime"].lower(), o, action == "wait")
        print(json.dumps(result))
        return 0 if result.get("ok") else 1
    if o.get("Agent"):
        o["Agent"] = o["Agent"].lower()
        if o["Agent"] == "ds":
            o["Agent"] = "claude"
        if o["Agent"] not in ROLES:
            raise ValueError("use neon, hydrogen, codex or claude")
    if o.get("Skills"):
        return team_skills.inventory(o)
    if o.get("History") or o.get("Policy"):
        history(o)
        return 0
    task = locate(o)
    controls = ("Compact", "Handoff", "EnableAutoCompact", "DisableAutoCompact")
    if sum(bool(o.get(k)) for k in controls) > 1:
        raise ValueError("select one context action")
    watching = o.get("Monitor") and o.get("Watch") and not o.get("Once")
    if o.get("Open") and watching:
        raise ValueError("use -Open outside continuous monitor")
    if action == "locate":
        print(task)
    elif any(o.get(k) for k in controls):
        context_guard.control(task, o)
    elif o.get("StopMonitor"):
        (task / "stop.monitor").touch()
    elif o.get("EnableRecovery"):
        if time.time() - read(task / "health.json", {}).get("at", 0) > 10:
            raise ValueError("wait for a live observation baseline")
        (task / "recovery.enabled").touch()
        event(task, "enable-recovery")
    elif o.get("Check"):
        cwd = task.parent.parent
        before = snapshot(cwd)
        rc = subprocess.run(o["Check"], cwd=cwd).returncode
        unchanged = snapshot(cwd) == before
        event(task, "check", snapshot=before, code=rc, unchanged=unchanged)
        return rc or int(not unchanged)
    else:
        if any(o.get(k) for k in ("Route", "Approve", "NextSlice", "Abandon", "CompleteStage")):
            update(task, o)
            o["Workflow"] = True
        if o.get("RefreshQuota") or o.get("Monitor"):
            account(time.time(), force=bool(o.get("RefreshQuota")))
        while True:
            if watching and sys.stdout.isatty() and os.getenv("TERM") != "dumb":
                print("\033[2J\033[H", end="")
            panel(task, o)
            if o.get("Report"):
                history(o)
            if not watching:
                break
            sys.stdout.flush()
            time.sleep(2)
    return 0


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8-sig")
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        sys.exit(main(sys.argv[1]))
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        print(json.dumps(dict(ok=False, error=type(exc).__name__,
                              reason=str(exc) if isinstance(exc, ValueError) else "check task state and runtime")))
        sys.exit(2)
