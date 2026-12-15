"""Integration checks with isolated skill roots and deterministic terminal turns."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from unittest.mock import patch

import context_guard as guard
import diagrams
import full_flow as full
import scheduler as s
import team_skills as skills
import telemetry
import test_team
import team
import watchdog
from team_core import journal, read, save


class WorkflowTests(test_team.TeamFixture):
    def test_monitor_snapshot_and_watch(self):
        for opts in ({}, {"Once": True}, {"Watch": True}):
            payload = json.dumps(dict(Monitor=True, **opts))
            with self.subTest(opts=opts), patch.object(team, "locate", return_value=self.task), \
                    patch.object(team, "account") as quota, \
                    patch.object(team, "panel") as render, patch.object(team.time, "sleep", side_effect=KeyboardInterrupt) as sleep, \
                    patch.object(team.sys, "stdin", io.StringIO(payload)), \
                    contextlib.redirect_stdout(io.StringIO()):
                if "Watch" in opts:
                    self.assertRaises(KeyboardInterrupt, team.main, "panel")
                    sleep.assert_called_once_with(2)
                else:
                    self.assertEqual(team.main("panel"), 0)
                    sleep.assert_not_called()
                render.assert_called_once()
                quota.assert_called_once()
                self.assertFalse(quota.call_args.kwargs["force"])

    def test_monitor_layout_and_colors(self):
        save(self.task / "health.json", dict(at=time.time(), quota_failures=3,
             agents={"neon": dict(status="idle", total=[93917, 1278, 28996, 0])},
             pools={"agy/gemini-5h": dict(left=99.3)}))
        for tty, width, disabled in ((False, 100, ""), (True, 62, ""), (True, 100, "1")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), patch.object(out, "isatty", return_value=tty), \
                    patch.dict(os.environ, TERM="xterm", NO_COLOR=disabled, COLUMNS=str(width)):
                team.panel(self.task, dict(Monitor=True, Agent="neon"))
            view = out.getvalue()
            self.assertEqual("\033[" in view, tty and not disabled)
            self.assertEqual("输入/输出" in view, width < 80)
            for value in ("93,917", "30.9%", "99.3%", "查询失败 3 次"):
                self.assertIn(value, view)
            self.assertNotIn("hydrogen", view)

    def test_agy_status_command_literal_arguments(self):
        if not shutil.which("powershell.exe"):
            self.skipTest("Windows status command")
        for role, folder in (("neon", "plain"), ("hydrogen", "tool kit's copy")):
            scripts = self.root / folder
            scripts.mkdir()
            for name in ("telemetry.py", "team_core.py", "team_skills.py"):
                shutil.copyfile(Path(__file__).with_name(name), scripts / name)
            with patch.object(telemetry, "__file__", str(scripts / "telemetry.py")):
                args = telemetry.status_command(self.task, role).split()
            subprocess.run(args, cwd=self.task, check=True, capture_output=True, timeout=15,
                           env=dict(os.environ, USERPROFILE=str(self.root)),
                           input=b'{"session_id":"abcde123abcde123abcde123abcde123","context_window":{"used_percentage":42}}')
            self.assertEqual(read(self.task / (role + ".metrics.json"))["context"], 42)

    def test_tui_claude_resolves_in_pane_without_profile(self):
        shell = shutil.which("powershell.exe") or shutil.which("pwsh")
        if not shell:
            self.skipTest("PowerShell unavailable")
        script = self.root / "probe.ps1"
        script.write_text("""param([string]$Launcher)
function herdr {
    $global:LASTEXITCODE = 0
    switch ($args[0..1] -join ' ') {
        'workspace create' { '{"result":{"workspace":{"workspace_id":"w"},"root_pane":{"pane_id":"p1"}}}' }
        'pane split' { '{"result":{"pane":{"pane_id":"p2"}}}' }
        'pane run' { Set-Content -Path pane.txt -Value $args[3] -Encoding UTF8 }
        'agent get' { '{"result":{"agent":{"agent":"claude"}}}' }
        default { '{}' }
    }
}
& $Launcher -Tui -TaskId probe -NoMonitor -SkipKickoff -NamePrefix probe
""", encoding="ascii")
        subprocess.run([shell, "-NoProfile", "-File", str(script), str(Path(__file__).with_name("agent-team.ps1"))],
                       cwd=self.root, env=dict(os.environ, HERDR_TEAM_HOME=str(self.root / "home")),
                       check=True, timeout=15, capture_output=True)
        self.assertIn("claude '--settings'", (self.root / "pane.txt").read_text("utf-8-sig"))
        state = read(self.root / ".herdr-flow/probe/state.json")
        self.assertEqual(state["agents"]["claude"]["name"], "probe-claude-tester")

    def test_launcher_preserves_default_project(self):
        shell = shutil.which("powershell.exe") or shutil.which("pwsh")
        if not shell:
            self.skipTest("PowerShell unavailable")
        scripts = self.root / "toolkit"
        scripts.mkdir()
        for name in ("agent-team.ps1", "team-common.ps1"):
            shutil.copyfile(Path(__file__).with_name(name), scripts / name)
        # Stop at parameter binding so this test never creates real terminals.
        for name, flag in (("start-herdr-team.ps1", ["-Tui"]), ("start-desktop-team.ps1", [])):
            (scripts / name).write_text(
                'param([string]$ProjectPath = (Get-Location).Path)\n'
                'if ($ProjectPath -ne (Get-Location).Path) { throw "wrong project" }\n'
                'Write-Output "bound"\n', encoding="ascii")
            output = subprocess.check_output(
                [shell, "-NoProfile", "-File", str(scripts / "agent-team.ps1"), *flag], cwd=self.root)
            self.assertEqual(output.strip(), b"bound")

    def plan(self, types=""):
        s.update(self.task, {"Route": "Full"})
        (self.task / "requirements.md").write_text("expected public behavior")
        s.update(self.task, {"CompleteStage": "GRILL"})
        s.update(self.task, {"CompleteStage": "TO_SPEC", "DiagramTypes": types})

    def bundle(self, kind="code"):
        self.plan()
        self.finish(self.start("SPEC"))
        self.rows = [dict(id="B", depends=["A"], risk="high", size="small", acceptance=["b"]),
                     dict(id="A", depends=[], risk="low", size="small", acceptance=["a"])]
        for row in self.rows:
            row["kind"] = kind
        save(self.task / "tickets.json", self.rows)
        s.update(self.task, {"CompleteStage": "TICKETS"})

    def test_dependency_order_permissions_and_fixes(self):
        self.bundle()
        self.assertRaises(ValueError, self.start, "GREEN", Agent="claude")
        s.update(self.task, {"Approve": True})
        self.assertRaises(ValueError, self.start, "GREEN", TicketId="B")
        self.assertRaises(ValueError, self.start, "GREEN", TicketId="A")
        self.finish(self.start("GREEN", Agent="claude"))
        self.assertRaises(ValueError, self.start, "VERIFY")
        self.finish(self.start("VERIFY", Agent="hydrogen"), "FAIL")
        self.finish(self.start("GREEN", Agent="claude"))
        self.finish(self.start("VERIFY", Agent="hydrogen"))
        self.assertRaises(ValueError, self.start, "GREEN", Agent="claude")
        self.finish(self.start("GREEN"))
        self.assertRaises(ValueError, self.start, "VERIFY", Parallel=True)
        self.finish(self.start("VERIFY"))
        self.finish(self.start("REVIEW"), "CHANGES_REQUESTED")
        self.assertRaises(ValueError, self.start, "GREEN")
        self.finish(self.start("GREEN", TicketId="A", Agent="claude"))
        self.assertEqual(self.flow()["verified"], [])
        self.assertEqual(self.flow()["fixes"], 2)

    def test_malformed_tickets(self):
        row = dict(id="a", risk="low", size="small", acceptance=["check"], depends=[])
        for bad in (dict(acceptance=[" "]), dict(depends=["b"]), dict(depends=["a"]),
                    dict(executor="hydrogen"), dict(verifier="claude"), dict(size=None), dict(id="../")):
            save(self.task / "tickets.json", [dict(row, **bad)])
            self.assertRaises(ValueError, full.tickets, self.task)
        save(self.task / "tickets.json", [row, row])
        self.assertRaises(ValueError, full.tickets, self.task)

    def test_verifier_evidence(self):
        run = dict(criteria=2)
        self.assertFalse(full.verify_criteria(run, "PASS", "AC 1 PASS tested"))
        self.assertFalse(full.verify_criteria(run, "PASS", "AC 1 PASS tested\nAC 2 FAIL wrong"))
        self.assertTrue(full.verify_criteria(run, "FAIL", "AC 1 PASS tested\nAC 2 FAIL wrong"))
        self.assertTrue(full.verify_criteria(run, "PASS", "AC 1 PASS tested\nAC 2 PASS checked"))

    def test_fast_requires_independent_verification(self):
        s.update(self.task, dict(Route="Auto", Small=True, Verifiable=True, Independent=True))
        s.update(self.task, dict(Approve=True))
        self.assertRaises(ValueError, self.start, "GREEN")
        self.finish(self.start("GREEN", Agent="claude"))
        self.assertRaises(ValueError, self.start, "VERIFY")
        self.finish(self.start("VERIFY", Agent="hydrogen"))
        self.assertIn("completed", self.flow())

    def test_approval_pins_inputs(self):
        self.bundle()
        path = self.task / "tickets.json"
        save(path, self.rows[::-1])
        self.assertRaises(ValueError, s.update, self.task, {"Approve": True})
        save(path, self.rows)
        s.update(self.task, {"Approve": True})
        self.assertRaises(ValueError, s.update, self.task, {"Approve": True})
        run = self.start("GREEN", Agent="claude")
        (self.task / "plan.md").write_text("changed")
        self.assertEqual(self.finish(run)["result"], "INVALID")
        self.assertRaises(ValueError, self.start, "GREEN", Agent="claude")
        s.update(self.task, {"Route": "Full"})
        self.assertNotIn("approved", self.flow())

    def test_discussion_breaker(self):
        self.plan()
        self.finish(self.start("SPEC"), "NEEDS_DISCUSSION")
        self.finish(self.start("DISCUSS"))
        self.finish(self.start("SPEC"), "NEEDS_DISCUSSION")
        self.finish(self.start("DISCUSS"), "STILL_DISAGREE")
        self.assertRaises(ValueError, self.start, "DISCUSS")
        self.assertRaises(ValueError, s.update, self.task, {"Approve": True})

    def install_browser_skill(self, name):
        folder = self.root / "skills" / name
        folder.mkdir()
        (folder / "SKILL.md").write_text(name)

    @patch.object(skills.shutil, "which", return_value="ego-browser.exe")
    def test_web_verify_fallback_and_isolation(self, which):
        self.enterContext(patch.object(Path, "home", return_value=self.root))
        with self.assertRaisesRegex(ValueError, "webapp-testing"):
            skills.grant(self.task, "claude", "VERIFY", "web")
        self.install_browser_skill("webapp-testing")
        for role in ("claude", "hydrogen"):
            self.assertNotIn("ego-browser", skills.resources(role, "VERIFY", "web"))
        self.install_browser_skill("ego-browser")
        for role in ("claude", "hydrogen"):
            self.assertTrue(set(skills.WEB_VERIFY) <= skills.resources(role, "VERIFY", "web").keys())
            self.assertNotIn("ego-browser", skills.resources(role, "VERIFY", "code"))
            self.assertNotIn("ego-browser", skills.resources(role, "GREEN", "web"))
            self.assertNotIn("Skill(ego-browser)", skills.session_settings(role)["permissions"]["deny"])
        self.assertNotIn("ego-browser", skills.resources("claude", "RED", "web"))
        self.assertIn("Skill(ego-browser)", skills.session_settings("codex")["permissions"]["deny"])
        which.return_value = None
        paths = read(skills.grant(self.task, "claude", "VERIFY", "web"))["skills"]
        self.assertIn("webapp-testing", paths)
        self.assertNotIn("ego-browser", paths)

    @patch.object(skills.shutil, "which", return_value="ego-browser.exe")
    def test_full_web_verifier_switch(self, which):
        self.enterContext(patch.object(Path, "home", return_value=self.root))
        self.install_browser_skill("ego-browser")
        self.bundle("web")
        s.update(self.task, {"Approve": True})
        for executor, verifier in (("claude", "hydrogen"), ("hydrogen", "claude")):
            self.finish(self.start("GREEN", Agent=executor))
            self.finish(self.start("VERIFY", Agent=verifier))
            self.assertIn("ego-browser", read(self.task / f"{verifier}.skills.json")["skills"])
        self.finish(self.start("REVIEW"))

    @patch.object(skills.shutil, "which", return_value="ego-browser.exe")
    def test_standard_web_plan(self, which):
        self.install_browser_skill("ego-browser")
        (self.task / "plan.md").write_text("approved\nVERIFY: web\n", encoding="utf-8-sig")
        s.update(self.task, {"Route": "Standard"})
        s.update(self.task, {"Approve": True})
        for stage in ("RED", "GREEN", "VERIFY", "REVIEW"):
            run = self.start(stage)
            manifest = read(self.task / (run["role"] + ".skills.json"))
            self.assertEqual("ego-browser" in manifest["skills"], stage == "VERIFY")
            self.finish(run)

    def test_skill_isolation_and_fallback(self):
        roots = skills.roots().copy()
        roots["claude"] = [self.root / ".kscc/skills"]
        with patch.object(skills, "roots", return_value=roots):
            manifest = skills.grant(self.task, "claude", "VERIFY")
            self.assertEqual(set(read(manifest)["skills"]), {"tdd", "domain-modeling"})
            self.assertRaises(ValueError, skills.grant, self.task, "claude", "SPEC")
            self.assertFalse(roots["claude"][0].exists())
            with patch.object(skills.Path, "is_file", return_value=False):
                self.assertRaises(ValueError, skills.grant, self.task, "claude", "VERIFY")
        telemetry.settings(self.task, False)
        config = read(self.task / "hydrogen.settings.json")
        self.assertNotIn("statusLine", config)
        self.assertIn("Skill(to-spec)", config["permissions"]["deny"])
        self.assertNotIn("Skill(implement)", config["permissions"]["deny"])

    def test_diagrams_local_svg_and_invalid_source(self):
        path = self.task / "flow.drawio"
        for bad in ("not xml", "<mxfile/>", '<mxfile url="https://example.com"/>'):
            path.write_text(bad)
            self.assertRaises(ValueError, diagrams.fingerprint, [path])
        def export(args, **opts):
            self.assertEqual(args[-1], str(path))
            Path(args[-2]).write_text("<svg/>")
        with patch.object(diagrams, "executable", return_value="drawio"), patch.object(
                diagrams.subprocess, "run", side_effect=export):
            self.assertEqual(diagrams.export([path]), [])
        self.assertTrue(path.with_suffix(".svg").is_file())

    def test_empty_diagram_view_and_local_open(self):
        with contextlib.redirect_stdout(io.StringIO()), patch.object(team.os, "startfile", create=True) as launch:
            team.panel(self.task, {"Diagrams": True})
            launch.assert_not_called()
            team.panel(self.task, {"Diagrams": True, "Open": True})
            launch.assert_called_once_with(str(self.task / "diagrams"))

    def test_stale_design_cannot_reach_approval(self):
        self.plan("er")
        self.finish(self.start("SPEC"))
        path = diagrams.directory(self.task, "DESIGN") / "er.drawio"
        path.write_text('<mxfile><diagram><mxGraphModel><root><mxCell vertex="1"/></root></mxGraphModel></diagram></mxfile>')
        self.assertEqual(self.finish(self.start("DESIGN"))["result"], "INVALID")
        self.assertEqual(self.flow()["next"], ["DESIGN"])
        self.assertRaises(ValueError, s.update, self.task, {"Approve": True})

    def test_desktop_and_tui_dispatch_sequence(self):
        for runtime in ("desktop", "tui"):
            task = self.root / ".herdr-flow" / runtime
            task.mkdir()
            save(task / "state.json", dict(runtime=runtime, monitor=False, version="2.1", agents=self.agents))
            (task / "plan.md").write_text("Add a tested function")
            s.update(task, {"Route": "Standard"})
            seq = 0
            def terminal(rt, agent):
                self.assertEqual(rt, runtime)
                return dict(id=agent, status="idle", seq=seq)
            def send(*args, **kwargs):
                nonlocal seq
                self.assertEqual(args[0], "hc" if runtime == "desktop" else "herdr")
                run = read(task / "workflow.json")["runs"][-1]
                self.assertIn(run["id"], " ".join(args))
                seq += 1
                rid = run["id"]
                (task / run["file"]).write_text(
                    f"RUN_ID: {rid}\nSTATUS: {run['positive']}\nevidence {seq}\nEND_RUN: {rid}")
                return {"ok": True}
            with patch.object(s, "live", terminal), patch.object(s, "command", send):
                for stage in ("RED", "GREEN", "VERIFY", "REVIEW"):
                    role, name, *_ = s.STEPS[stage]
                    opts = dict(Agent=role, ExpectedFile=str(task / (name + ".md")), Stage=stage)
                    if stage == "RED":
                        self.assertRaises(ValueError, s.dispatch, runtime, opts)
                        self.assertEqual(seq, 0)
                        s.update(task, {"Approve": True})
                    run = s.dispatch(runtime, opts)
                    self.assertTrue(run["ok"])
                    self.assertTrue(s.dispatch(runtime, dict(opts, RunId=run["id"]), True)["ok"])
            self.assertEqual(seq, 4)
            self.assertIn("completed", read(task / "workflow.json"))

    def setup_context(self):
        s.update(self.task, {"Route": "Direct"})
        s.update(self.task, {"Approve": True})
        self.live = dict(id="claude", seq=2, status="idle")

    def sample(self, ctx, **kw):
        metric = dict(context=ctx, at=time.time(), session_key="bound")
        metric.update(kw)
        save(self.task / "health.json", {"agents": {"claude": metric}})
        return guard.observe(self.task, "claude", self.live, metric)

    def test_thresholds_pending_reports_and_recovery(self):
        self.setup_context()
        self.sample(75)
        self.assertTrue((self.task / "claude.checkpoint.json").exists())
        self.assertFalse((self.task / "claude.handoff.json").exists())
        self.sample(85)
        self.assertTrue((self.task / "claude.handoff.json").exists())
        run = self.start("LIGHT")
        with patch.object(guard, "command") as send:
            self.sample(92)
            send.assert_not_called()
        self.assertTrue(self.finish(run)["ok"])
        self.assertRaises(ValueError, guard.check_dispatch, self.task, self.flow(), "claude")
        self.sample(50)
        self.finish(self.start("VERIFY", Agent="hydrogen"))
        self.assertIn("completed", self.flow())

    def test_compaction_is_single_flight_and_never_completes_run(self):
        self.setup_context()
        metric = dict(context=90, at=time.time(), session_key="bound")
        with patch.object(guard, "live", return_value=self.live), patch.object(
                guard, "command", return_value={"ok": True}) as send, ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda _: guard.observe(self.task, "claude", self.live, metric), range(4)))
            send.assert_called_once()
            self.assertIn("/compact", send.call_args.args)
            self.assertRaises(ValueError, self.start, "LIGHT")
            self.live["seq"] += 1
            self.assertEqual(self.sample(90)["status"], "pending")
            self.assertEqual(self.sample(20)["status"], "verified")
            self.assertFalse(self.flow()["runs"])
            self.assertNotIn("completed", self.flow())
            self.start("LIGHT")
            send.assert_called_once()

    def test_failure_and_disable(self):
        self.setup_context()
        with contextlib.redirect_stdout(io.StringIO()), patch.object(guard, "live", return_value=self.live), patch.object(
                guard, "command", return_value={}) as send:
            guard.control(self.task, {"DisableAutoCompact": True})
            self.sample(91)
            guard.control(self.task, {"EnableAutoCompact": True})
            self.sample(91, at=1)
            send.assert_not_called()
            self.assertEqual(self.sample(91)["status"], "confirm")
            self.assertEqual(self.sample(91)["status"], "confirm")
            self.assertRaises(ValueError, self.start, "LIGHT")
            send.assert_called_once()

    def test_watch_desktop_verifies_compaction_without_resending(self):
        self.setup_context()
        state = read(self.task / "state.json")
        state["runtime"] = "herdr-desktop-hc"
        save(self.task / "state.json", state)
        watch = watchdog.Watch(self.task)
        ctx = 93
        def terminal(rt, agent):
            return dict(id=agent, status="idle", seq=1)
        def collect(task, role, *args):
            return dict(sid=role, at=time.time(), context=ctx if role == "claude" else 0)
        with ThreadPoolExecutor(5) as pool, patch.object(watchdog, "live", terminal), patch.object(
                guard, "live", terminal), patch.object(telemetry, "collect", collect), patch.object(
                guard, "command", return_value={"ok": True}) as send, patch.object(guard, "HOME", self.root):
            save(self.root / "recent.json", [str(self.task)])
            watch.sample(pool)
            watch.sample(pool)
            send.assert_called_once_with("hc", "send", "claude", "/compact", "--if", "idle", "--json")
            self.assertRaises(ValueError, guard.check_interactive, "desktop", "claude", self.live)
            ctx = 21
            watch.sample(pool)
            guard.check_interactive("desktop", "claude", self.live)
            self.assertEqual(self.flow()["compactions"][0]["status"], "verified")
            self.assertNotIn("completed", self.flow())
            self.assertEqual(self.flow()["runs"], [])

    def test_stalled_compaction_requires_confirmation(self):
        self.setup_context()
        with patch.object(guard, "live", return_value=self.live), patch.object(
                guard, "command", return_value={"ok": True}) as send:
            self.sample(94)
            with journal(self.task) as f:
                f["compactions"][0]["sent"] -= 181
            self.assertEqual(self.sample(94)["status"], "confirm")
            self.assertEqual(self.sample(30)["status"], "confirm")
            op = guard.observe(self.task, "claude", self.live, dict(
                context=30, at=time.time(), session_key="bound"), manual=True)
            self.assertEqual(op["status"], "verified")
            send.assert_called_once()

    def test_related_and_clean_start(self):
        self.setup_context()
        new = self.task.parent / "new"
        new.mkdir()
        guard.reference(new, self.task.name)
        save(new / "state.json", {"related": self.task.name})
        self.assertIn("claude.handoff.json", guard.resume(new, {"runs": []}, "claude"))
        save(new / "state.json", {})
        self.assertEqual(guard.resume(new, {"runs": []}, "claude"), "")
        self.assertRaises(ValueError, guard.reference, new, "../test")
