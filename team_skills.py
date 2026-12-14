"""Role grants and local, stage-specific Skill discovery. Never install into a CLI home."""
import os
import shutil
from pathlib import Path

from team_core import ROLES, save

# The keys are the only roles allowed to perform a given stage.
BUILD = ("implement", "tdd", "codebase-design", "domain-modeling")
TEST = ("tdd", "domain-modeling")
WEB_VERIFY = ("ego-browser", "webapp-testing")
REVIEW = ("code-review", "codebase-design", "domain-modeling")
MATRIX = {
    "SETUP": {"neon": ("setup-matt-pocock-skills",)},
    "GRILL": {"neon": ("grill-with-docs", "grilling", "domain-modeling")},
    "EXPLORE": {"neon": ("grill-me", "improve-codebase-architecture")},
    "TO_SPEC": {"neon": ("to-spec", "codebase-design", "domain-modeling")},
    "SPEC": {"codex": REVIEW},
    "DISCUSS": {"codex": ("codebase-design",)},
    "DESIGN": {"codex": ("drawio-diagram",)},
    "CALIBRATE": {"codex": ("drawio-diagram",)},
    "TICKETS": {"neon": ("to-tickets",)},
    "TRIAGE": {"neon": ("triage",)},
    "RED": {"claude": TEST},
    "LIGHT": {"claude": BUILD},
    "GREEN": {"hydrogen": BUILD, "claude": BUILD},
    "VERIFY": {"claude": TEST, "hydrogen": TEST},
    "REVIEW": {"codex": REVIEW},
    "DEBUG": {"codex": ("triage", "codebase-design")},
    "LOG": {"claude": ("triage",)},
    "ADVISOR": {"claude": ()},
    "HANDOFF": {role: ("handoff",) for role in ROLES},
}


def roots():
    home = Path.home()
    agy = [home / ".gemini" / p for p in ("config/skills", "antigravity-cli/skills", "skills")]
    codex = Path(os.getenv("CODEX_HOME", home / ".codex")) / "skills"
    claude = Path(os.getenv("CLAUDE_CONFIG_DIR", home / ".claude")) / "skills"
    return dict(neon=agy, hydrogen=agy, claude=[claude],
                codex=[codex, codex / ".system", home / ".agents/skills"])


def resources(role, stage, kind=None):
    if role not in MATRIX.get(stage, {}):
        raise ValueError(f"{role} has no grant for {stage}")
    names = MATRIX[stage][role]
    web_verify = kind == "web" and stage == "VERIFY"
    if web_verify:
        names += WEB_VERIFY
    elif kind == "web" and stage == "RED":
        names += ("webapp-testing",)
    dirs = roots()
    # Resolve relative references in the original package, including companion files.
    search = dict.fromkeys(dirs[role] + dirs["neon"] + [Path.home() / ".claude/skills"] + dirs["codex"])
    result = {}
    for name in names:
        for root in search:
            path = root / name / "SKILL.md"
            if path.is_file() and path.stat().st_size:
                result[name] = str(path)
                break
        else:
            result[name] = None
    if web_verify:
        # Keep Playwright available for regression and runtime fallback.
        if not result["ego-browser"] or not shutil.which("ego-browser"):
            del result["ego-browser"]
        elif not result["webapp-testing"]:
            del result["webapp-testing"]
    return result


def grant(task, role, stage, kind=None):
    paths = resources(role, stage, kind)
    missing = [k for k, v in paths.items() if not v]
    if missing:
        raise ValueError("missing skills for " + stage + ": " + ", ".join(missing))
    target = task / f"{role}.skills.json"
    save(target, dict(role=role, stage=stage, skills=paths))
    return target


def inventory(o):
    missing = False
    for role, dirs in roots().items():
        if o.get("Agent") and role != o["Agent"]:
            continue
        print(f"[{role}]")
        if o.get("Installed"):
            seen = set()
            for root in dirs:
                names = {p.parent.name for p in root.glob("*/SKILL.md")} - seen
                print(root, len(names), ", ".join(sorted(names)))
                seen.update(names)
            if not o.get("CheckSkills"):
                continue
        for stage, roles in MATRIX.items():
            if role not in roles:
                continue
            row = resources(role, stage, "web")
            print(stage, ", ".join(row) or "-")
            if o.get("CheckSkills"):
                for name, path in row.items():
                    source = "native" if path and Path(path).parent.parent in dirs else "fallback"
                    missing |= not path
                    print(" ", name, source if path else "MISSING", path or "")
    return int(missing)


def session_settings(role):
    # Keep hooks, gateway and built-in commands (including /compact) enabled.
    allowed = {n for grants in MATRIX.values() for n in grants.get(role, ())}
    if role in MATRIX["VERIFY"]:
        allowed.update(WEB_VERIFY)
    installed = {p.parent.name for d in roots()[role] for p in d.glob("*/SKILL.md")}
    return {"permissions": {"deny": [f"Skill({name})" for name in sorted(installed - allowed)]}}
