import contextlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
import time
import unittest
from unittest.mock import patch
import uuid

import scheduler as s
import telemetry as t
import team
from team_core import journal, read, save
import watchdog as w
import team_skills


class TeamFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.task = self.root / ".herdr-flow" / "test"
        self.task.mkdir(parents=True)
        skills = self.root / "skills"
        for roles in team_skills.MATRIX.values():
            for names in roles.values():
                for name in names:
                    (skills / name).mkdir(parents=True, exist_ok=True)
                    (skills / name / "SKILL.md").write_text(name)
        mock_roots = patch.object(team_skills, "roots", return_value={k: [skills] for k in team.ROLES})
        mock_roots.start()
        self.addCleanup(mock_roots.stop)
        for mod in (w, t, team):
            p = patch.object(mod, "HOME", self.root)
            p.start()
            self.addCleanup(p.stop)
        self.agents = {k: {"name": k, "pane_id": k} for k in team.ROLES}
        save(self.task / "state.json", dict(runtime="tui", started=time.time(), monitor=True, agents=self.agents))
        (self.task / "plan.md").write_text("approved small change")
        with journal(self.task):
            pass

    def flow(self):
        return read(self.task / "workflow.json")

    def start(self, stage, **options):
        role, name, *_ = s.STEPS[stage]
        role = options.pop("Agent", role)
        path = self.task / (name + ".md")
        live = dict(status="idle", id=role, seq=1)
        return s.prepare(self.task, path, "tui", dict(Agent=role, Stage=stage, **options), live)[0]

    def finish(self, run, verdict=None, status="idle", seq=2):
        rid = run["id"]
        path = self.task / run["file"]
        result = verdict or run["positive"]
        checks = "".join(f"AC {i+1} {result} evidence\n" for i in range(run.get("criteria", 0)))
        path.write_text(f"RUN_ID: {rid}\nSTATUS: {result}\nevidence\n{checks}END_RUN: {rid}")
        return s.reconcile(self.task, rid, dict(status=status, seq=seq, id=run["role"]))


class TeamTests(TeamFixture):
    def test_role_usd_column(self):
        state = read(self.task / "state.json")
        state["agents"]["neon"]["model"] = "Gemini 4 Neon (Medium)"
        state["agents"]["hydrogen"]["model"] = "Gemini 4 Hydrogen (High)"
        save(self.task / "state.json", state)
        usage = dict(total=[93917, 1278, 28996, 0], status="idle")
        save(self.task / "health.json", dict(agents=dict(neon=usage, hydrogen=usage,
             codex=dict(usage, billing="actual", cost=.12), claude=usage)))
        for mode in ("Monitor", "Usage"):
            with contextlib.redirect_stdout(io.StringIO()) as out, patch.object(t, "CODEX", self.root), \
                    patch.dict("os.environ", COLUMNS="80"):
                team.panel(self.task, {mode: True})
            lines = out.getvalue().splitlines()
            for role, amount in [("neon", "~$0.2183"), ("hydrogen", "~$0.1091"),
                                 ("codex", "$0.1200"), ("claude", "~$0.0106–0.0212")]:
                self.assertIn(amount, next(line for line in lines if line.strip().startswith(role + " ")))

    def test_codex_account_is_independent_of_task(self):
        now = time.time()
        folder = self.root / "sessions" / time.strftime("%Y/%m/%d")
        folder.mkdir(parents=True)
        event = dict(type="event_msg", timestamp=now, payload=dict(type="token_count",
            info=dict(total_token_usage=dict(input_tokens=999)),
            rate_limits=dict(limit_id="codex", primary=dict(used_percent=20, window_minutes=300),
                             secondary=dict(used_percent=18, window_minutes=10080, resets_at=now+100))))
        (folder / "rollout-test.jsonl").write_text(json.dumps(event) + '\n{"partial"')
        h = {"pools": {"codex/default/primary": dict(at=now-10, left=99)}}
        with patch.object(t, "CODEX", self.root):
            pools = team.account_pools(h, now)
            self.assertEqual(len(pools), 2)
            self.assertEqual(pools["codex/codex/primary"]["left"], 80)
            self.assertEqual(pools["codex/codex/secondary"]["left"], 82)
            self.assertTrue(team.account_pools(h, now+400)["codex/codex/primary"]["stale"])
            self.assertNotIn("total", str(pools))
            self.assertEqual(t.collect(self.task, "codex", None, now), {"error": "session-unbound"})

    def test_model_and_reference_pricing(self):
        m = {"total": [100000, 10000, 50000, 0]}
        t.consume(m, dict(type="turn_context", payload=dict(model="gpt-6.3-astra")), True)
        self.assertEqual(team.model_label("codex", m)[0], "gpt-6.3-astra")
        self.assertEqual(team.api_reference(m["model"], m), (.82, .82))
        low, high = team.api_reference("deepseek-v4.1-flash", m)
        self.assertAlmostEqual(low, .01365)
        self.assertAlmostEqual(high, .0273)
        m["total"] = [300000, 0, 0, 0]
        self.assertEqual(team.api_reference(m["model"], m), (2.4, 4.8))
        t.consume(m, dict(type="turn_context", payload=dict(model="other")), True)
        self.assertIsNone(team.api_reference("gpt-6.3-astra", m))
        self.assertNotIn("cost", m)

    def test_codex_gateway_session_only(self):
        path = self.root / "gateway.db"
        sid = str(uuid.uuid4())
        with contextlib.closing(sqlite3.connect(path)) as db, db:
            db.execute("create table proxy_request_logs(session_id,total_cost_usd,app_type,status_code,created_at)")
            db.executemany("insert into proxy_request_logs values(?,?,'codex',200,11)", [(sid, .13), ("other", 9)])
        with patch.object(t, "GATEWAY", path), patch.object(t, "CODEX", self.root):
            result = t.collect(self.task, "codex", sid, 1)
            self.assertEqual(result["cost"], .13)
            self.assertEqual(result["billing"], "actual")

    def test_strict_flow(self):
        s.update(self.task, {"Route": "Auto", "HighRisk": True, "Small": True})
        self.assertRaises(ValueError, self.start, "LIGHT")
        self.assertRaises(ValueError, self.start, "SPEC")
        (self.task / "requirements.md").write_text("raise a validation error")
        s.update(self.task, {"CompleteStage": "GRILL"})
        s.update(self.task, {"CompleteStage": "TO_SPEC", "DiagramTypes": "architecture"})
        self.finish(self.start("SPEC"))
        self.assertRaises(ValueError, self.start, "RED")
        self.assertRaises(ValueError, s.update, self.task, {"Approve": True})
        design = self.start("DESIGN")
        xml = '<mxfile><diagram><mxGraphModel><root><mxCell vertex="1"/></root></mxGraphModel></diagram></mxfile>'
        (self.task / "diagrams/design/architecture.drawio").write_text(xml)
        with patch.object(s.diagrams, "executable", return_value=None):
            self.assertTrue(self.finish(design)["warnings"])
        save(self.task / "tickets.json", [dict(id="A", depends=[], risk="high", size="small", acceptance=["fails"])])
        s.update(self.task, {"CompleteStage": "TICKETS"})
        self.assertRaises(ValueError, self.start, "GREEN")
        s.update(self.task, {"Approve": True})
        for step in ["GREEN", "VERIFY", "REVIEW", "CALIBRATE"]:
            if step == "CALIBRATE":
                with patch.object(s.diagrams, "executable", return_value=None):
                    run = self.start(step)
                    (self.task / "diagrams/final/architecture.drawio").write_text(xml)
                    self.assertTrue(self.finish(run)["ok"])
                continue
            self.assertTrue(self.finish(self.start(step))["ok"])
        self.assertEqual(self.flow()["next"], [])
        self.assertEqual(len(list((self.task / "rounds").glob("*/*.md"))), 6)

    def test_no_stale_or_partial(self):
        s.update(self.task, {"Route": "Direct"})
        s.update(self.task, {"Approve": True})
        path = self.task / "exec-summary.md"
        path.write_text("RUN_ID: old\nSTATUS: DONE\nold evidence\nEND_RUN: old")
        run = self.start("LIGHT")
        self.assertIsNone(s.validate(run, path))
        for bad in ["PENDING", "DONE\nSTATUS: DONE", "PASS"]:
            self.assertNotIn("end", self.finish(run, bad))
        self.assertNotIn("end", self.finish(run, status="working"))
        self.assertNotIn("end", self.finish(run, status="blocked"))
        self.assertNotIn("end", self.finish(run, seq=1))
        self.assertRaises(ValueError, self.start, "LIGHT")
        with patch.object(s, "live", return_value=dict(status="idle", seq=2, id="claude")), patch.object(s, "command") as send:
            result = s.dispatch("tui", dict(Agent="claude", ExpectedFile=str(path)), True)
            self.assertTrue(result["ok"])
            send.assert_not_called()

    def test_timeout_and_resume_both(self):
        for runtime in ["tui", "desktop"]:
            folder = self.root / runtime
            folder.mkdir()
            path = folder / "exec-summary.md"
            o = dict(Agent="hydrogen", ExpectedFile=str(path), TimeoutMs=0, Prompt="secret")
            status = dict(status="idle", seq=1, id="p")
            with patch.object(s, "live", return_value=status), patch.object(s, "command", return_value={"ok": True}) as send:
                run = s.dispatch(runtime, o)
                self.assertEqual(run["status"], "timeout")
                self.assertRaises(ValueError, s.dispatch, runtime, o)
                rid = run["id"]
                path.write_text(f"RUN_ID: {rid}\nSTATUS: DONE\ncheck passed\nEND_RUN: {rid}")
                status["seq"] = 2
                self.assertTrue(s.dispatch(runtime, o, True)["ok"])
                self.assertEqual(send.call_count, 1)
                self.assertNotIn("secret", (folder / "workflow.json").read_text())

    def test_parallel_failure(self):
        s.update(self.task, {"Route": "Standard"})
        s.update(self.task, {"Approve": True})
        for step in ["RED", "GREEN"]:
            self.finish(self.start(step))
        with patch.object(s, "snapshot", return_value="fixed"):
            v = self.start("VERIFY", Parallel=True)
            r = self.start("REVIEW", Parallel=True)
            self.finish(r)
            self.finish(v, "FAIL")
        self.assertEqual(self.flow()["next"], ["GREEN", "VERIFY", "REVIEW"])

    def test_breaker(self):
        s.update(self.task, {"Route": "Direct"})
        s.update(self.task, {"Approve": True})
        for _ in range(4):
            self.finish(self.start("LIGHT"), "FAIL")
        self.assertRaises(ValueError, self.start, "LIGHT")

    def test_cache(self):
        self.assertEqual(t.counts(dict(input_tokens=20, cache_read_input_tokens=80,
                                      cache_creation_input_tokens=10)), [110, 0, 80, 10])
        self.assertEqual(t.counts(dict(input_tokens=100, cached_input_tokens=80, output_tokens=10,
                                      reasoning_output_tokens=5), True), [100, 10, 80, 0])
        m = {}
        t.add(m, [100, 0, 90, 0])
        t.add(m, [900, 0, 10, 0])
        self.assertEqual(t.ratio(m["total"]), "10.0%")

    def test_concurrent_sources(self):
        ids = [str(uuid.uuid4()) for _ in range(4)]
        with patch.object(t, "AGY", self.root), contextlib.redirect_stdout(io.StringIO()):
            for role, sid in zip(team.ROLES[:2], ids):
                obj = dict(email="sensitive", session_id=sid, context_window=dict(
                    current_usage=dict(input_tokens=10, output_tokens=1)),
                    quota={"shared": {"remaining_fraction": .5}})
                for _ in range(2):
                    t.statusline(self.task, role, json.dumps(obj).encode())
                m = t.collect(self.task, role, sid, 0)
                self.assertNotIn("sensitive", str(m))
                self.assertEqual(m["total"][0], 10)
                self.assertIn("error", t.collect(self.task, role, ids[2], 0))
        data = [read(self.task / (k + ".metrics.json")) for k in ("neon", "hydrogen")]
        self.assertEqual(len(data[0]["pools"] | data[1]["pools"]), 1)
        with patch.object(t, "CODEX", self.root), patch.object(t, "CLAUDE", self.root), patch.object(t, "GATEWAY", self.root / "missing"):
            for role, sid in zip(["codex", "claude"], ids[2:]):
                self.assertEqual(t.collect(self.task, role, sid, 0)["sid"], sid)

    def test_rotation(self):
        p = self.root / "x"
        m = {"sid": "a"}
        def line(i):
            return json.dumps(dict(type="assistant", sessionId="a", requestId=i,
                                   message=dict(usage=dict(input_tokens=7)))) + "\n"
        p.write_text(line("one") + line("one") + "{")
        t.tail(p, m, False)
        self.assertEqual(m["total"][0], 7)
        p.write_text(line("two"))
        t.tail(p, m, False)
        self.assertEqual(m["total"][0], 14)
        t.consume(m, dict(payload=dict(type="token_count", info=dict(
            total_token_usage=dict(input_tokens=100), last_token_usage=dict(input_tokens=22),
            model_context_window=100), rate_limits=dict(primary=dict(used_percent=90)))), True)
        self.assertEqual(m["context"], 22)
        self.assertEqual(m["pools"]["codex/default/primary"]["left"], 10)

    def test_gateway(self):
        path = self.root / "test.db"
        with contextlib.closing(sqlite3.connect(path)) as db, db:
            db.execute("create table proxy_request_logs(request_id,session_id,total_cost_usd,latency_ms,cache_read_tokens,app_type,status_code,created_at,model)")
            for i, sid in enumerate(["abc", "xyz"]):
                db.execute("insert into proxy_request_logs values(?,?,1,200,30,'claude-desktop',200,11,'deepseek-v4.1-flash')", (str(i), sid))
        with patch.object(t, "GATEWAY", path):
            result = t.gateway({"sid": "abc"}, 1)
            self.assertEqual(result["cost"], 1)
            self.assertEqual(result["unassigned"], 1)

    def test_reconnect(self):
        stream = w.Events("fake")
        with patch.object(w.subprocess, "Popen", side_effect=OSError), patch.object(stream.stop, "wait", side_effect=[False, True]):
            stream.follow()
        self.assertEqual(stream.reconnects, 1)

    def test_alerts(self):
        watch = w.Watch(self.task)
        with patch.object(w, "command") as notify:
            watch.alert("neon", "blocked", 1)
            watch.alert("neon", "blocked", 4)
            self.assertEqual(len(watch.incidents), 1)
            notify.assert_called_once()
        self.assertEqual(w.stall(180), "observe")
        self.assertEqual(w.stall(600), "diagnose")
        self.assertEqual(w.hint({}, dict(context=87, last=[100, 0, 98]), 1), "retain")
        self.assertEqual(w.hint({}, dict(context=93), 1), "handoff")
        self.assertEqual(w.hint({}, dict(context=93), 0), "retain")

    def test_quota_pause_and_manual_recovery(self):
        save(self.root / "account.json", dict(pools={"agy/test": dict(at=1, left=55)}))
        with patch.object(w, "command", return_value={}) as query:
            for attempt in range(1, 4):
                result = w.account(attempt * 2000)
                self.assertEqual(result["fails"], attempt)
                self.assertEqual(w.account(attempt * 2000 + 1), result)
            self.assertEqual(w.account(100000)["pools"]["agy/test"]["left"], 55)
            self.assertEqual(query.call_count, 3)
            query.return_value = {"quota": {"test": {"remaining_fraction": .75}}}
            with patch.object(team, "locate", return_value=self.task), \
                    patch.object(team.sys, "stdin", io.StringIO('{"RefreshQuota":true}')), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(team.main("panel"), 0)
            self.assertIn("agy/test", out.getvalue())
            self.assertEqual(query.call_count, 4)
            self.assertEqual(read(self.root / "account.json")["fails"], 0)

    def test_watch_finishes_without_launching_agy(self):
        s.update(self.task, {"Route": "Direct"})
        s.update(self.task, {"Approve": True})
        self.finish(self.start("LIGHT", Agent="claude"))
        self.finish(self.start("VERIFY", Agent="hydrogen"))
        watch = w.Watch(self.task)
        with patch.object(w, "live", side_effect=lambda runtime, name: dict(id=name, status="idle")), \
                patch.object(w.tm, "collect", return_value={}), patch.object(w, "account") as quota, \
                patch.object(w, "command", return_value={}), patch.object(w.time, "sleep", side_effect=AssertionError):
            watch.run()
            quota.assert_not_called()
        self.assertTrue(watch.recorded)
        self.assertEqual(set(read(self.task / "health.json")["agents"]), set(team.ROLES))
        self.assertIn("watch-stopped", (self.task / "events.jsonl").read_text(encoding="utf-8"))

    def test_tui_ready_checks_dialog_without_quota(self):
        with patch.object(team.sys, "argv", ["team.py", "ready", "tui", "neon", "False"]), \
                patch.object(team, "live", return_value=dict(status="idle")), patch.object(team.time, "sleep"), \
                patch.object(team, "startup_dialog", side_effect=[True, False]), patch.object(team, "account") as quota:
            self.assertEqual(team.main("ready"), 1)
            self.assertEqual(team.main("ready"), 0)
            quota.assert_not_called()

    def test_watch_resume_after_missing(self):
        s.update(self.task, {"Route": "Direct"})
        s.update(self.task, {"Approve": True})
        run = self.start("LIGHT")
        watch = w.Watch(self.task)
        (self.task / "recovery.enabled").touch()
        def terminal(runtime, name):
            return dict(id=name, status="idle", seq=2)
        with ThreadPoolExecutor(5) as pool, patch.object(w, "live", terminal), patch.object(
                w.tm, "collect", side_effect=lambda *a: {}), patch.object(w, "activity"), patch.object(
                w, "command", return_value={}), patch.object(s, "command") as send:
            watch.sample(pool)
            self.assertFalse(watch.health["recovery"])
            watch.sample(pool)
            self.assertTrue(any(i["kind"] == "missing_or_invalid" for i in watch.incidents))
            self.finish(run, status="working")
            watch.sample(pool)
            self.assertTrue(self.flow()["runs"][-1]["ok"])
            self.assertTrue(watch.incidents[-1]["resolved"])
            send.assert_not_called()

    def test_advisor_budget(self):
        s.update(self.task, {"Route": "Direct"})
        save(self.task / "incidents.json", [dict(id="abc", kind="diagnose", role="neon")])
        run = self.start("ADVISOR", Incident="abc", Prompt="private")
        self.finish(run)
        self.assertNotIn("private", str(self.flow()))
        self.assertRaises(ValueError, self.start, "ADVISOR", Incident="abc")

    def test_verified_rates_and_expiry(self):
        save(self.root / "rates.json", [dict(model="m", version="v1", verified=True,
             until=20, input=2, output=1, read=1, write=2, **{"from": 1})])
        m = {}
        t.price(m, "m", 10, [100, 10, 90, 0])
        self.assertAlmostEqual(m["estimate"], .00012)
        t.price(m, "m", 21, [100, 10, 90, 0])
        self.assertTrue(m["unpriced"])

    def test_policy_gate(self):
        f = dict(completed=10, started=1, mode="Fast", runs=[dict(role="neon", stage="GREEN", result="DONE", ok=True)],
                 fixes=0, human_seconds=0)
        with contextlib.redirect_stdout(io.StringIO()):
            for i in range(19):
                w.record(self.root / str(i), f, {})
            o = dict(Policy="approve", Proposal="Fast-retain-routing")
            self.assertRaises(ValueError, team.history, o)
            w.record(self.root / "20", f, {})
            team.history(o)
            team.history(dict(o, Policy="rollback"))


if __name__ == "__main__":
    unittest.main()
