"""Local Draw.io artifacts. Only fixed filenames under the current task are accepted."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET

from team_core import digest

TYPES = ("architecture", "flow", "sequence", "er", "permissions")


def directory(task, stage):
    root = task / "diagrams"
    folder = root / ("design" if stage == "DESIGN" else "final")
    if folder.resolve() != task.resolve() / "diagrams" / folder.name:
        raise ValueError("unsafe diagram directory")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def sources(task, flow, stage):
    if not flow.get("diagrams"):
        return []
    folder = directory(task, stage)
    return [folder / (kind + ".drawio") for kind in flow["diagrams"] if kind in TYPES]


def fingerprint(paths):
    hashes = {}
    for path in paths:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 10_000_000:
            raise ValueError("missing or unsafe diagram " + path.name)
        raw = path.read_bytes()
        if re.search(rb"<!DOCTYPE|<!ENTITY|(?:https?|file)://|\x00", raw, re.I):
            raise ValueError("use self-contained, uncompressed UTF-8 diagrams")
        try:
            root = ET.fromstring(raw)
        except ET.ParseError as exc:
            raise ValueError("invalid Draw.io XML") from exc
        cells = root.findall("./diagram/mxGraphModel/root/mxCell")
        if root.tag != "mxfile" or not any(c.get("vertex") == "1" for c in cells):
            raise ValueError("expected editable uncompressed Draw.io graph")
        hashes[path.name] = digest(raw)
    return hashes


def executable():
    for key in ("ProgramFiles", "LOCALAPPDATA"):
        if os.getenv(key):
            root = Path(os.environ[key])
            for folder in (root, root / "Programs"):
                exe = folder / "draw.io/draw.io.exe"
                if exe.is_file():
                    return str(exe)
    return shutil.which("drawio") or shutil.which("draw.io")


def export(paths):
    exe = executable()
    warnings = []
    for path in paths:
        preview = path.with_suffix(".svg")
        preview.unlink(missing_ok=True)
        if exe:
            try:
                subprocess.run([exe, "--export", "--format", "svg", "--output", str(preview), str(path)],
                               timeout=45, capture_output=True, check=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if (not preview.is_symlink() and preview.is_file()
                        and ET.parse(preview).getroot().tag.split("}")[-1] == "svg"):
                    continue
            except (OSError, subprocess.SubprocessError, ET.ParseError):
                pass
            preview.unlink(missing_ok=True)
        warnings.append(path.name + " source saved, local SVG export " + ("failed" if exe else "unavailable"))
    return warnings
