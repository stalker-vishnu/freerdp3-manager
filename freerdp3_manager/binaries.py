"""Discover FreeRDP client binaries and read what they support from the binary itself.

The option list is parsed from `<binary> /help`, build flags from `/buildconfig`,
so a new FreeRDP release (e.g. 3.34) shows up without code changes.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field

CANDIDATES = ["sdl-freerdp3", "xfreerdp3"]

_OPT_RE = re.compile(r"^(?:\[[+\-|/]+\]|[+\-/])([A-Za-z0-9][\w\-]*)")
_DESC_COL = 38


@dataclass
class HelpOption:
    name: str  # "gfx", "multitransport", "v"
    syntax: str  # "/gfx[:[progressive[:on|off]|..." as printed
    description: str
    kind: str  # "value" (/x:..), "enable" (+x), "disable" (-x), "toggle" ([+|/]x)

    @property
    def flag(self) -> str:
        """The switch as typed: "/gfx:", "+aero", "-authentication", "/multitransport"."""
        value = self.kind == "value" and not self.args.startswith("[")  # "/gfx[:…]": value optional
        return {"enable": "+", "disable": "-", "toggle": "+"}.get(self.kind, "/") + self.name + \
            (":" if value else "")

    @property
    def args(self) -> str:
        """Syntax after the switch: "<addin>[,<options>]" for "/a: <addin>[,<options>]"."""
        m = _OPT_RE.match(self.syntax)
        rest = self.syntax[m.end():] if m else self.syntax
        return rest.lstrip(":").strip()


@dataclass
class BinaryInfo:
    requested: str
    path: str | None = None
    version: str = ""
    buildconfig: dict[str, str] = field(default_factory=dict)
    options: list[HelpOption] = field(default_factory=list)
    error: str = ""

    def has(self, name: str) -> bool:
        return any(o.name == name for o in self.options)

    def build_flag(self, key: str) -> str:
        return self.buildconfig.get(key, "?")

    @property
    def summary(self) -> str:
        if self.error:
            return self.error
        udp = self.build_flag("WITH_RDPEUDP")
        h264 = self.build_flag("WITH_GFX_H264")
        hw = self.build_flag("WITH_FFMPEG_HWACCEL")
        hevc = self.build_flag("WITH_GFX_AZURE")
        return f"FreeRDP {self.version} · RDPEUDP={udp} · H264={h264} · HEVC={hevc} · HWACCEL={hw}"


def _run(path: str, arg: str) -> str:
    env = dict(os.environ, LC_ALL="C", WLOG_LEVEL="OFF")
    try:
        r = subprocess.run(
            [path, arg],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=10,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout


def _split_desc(line: str) -> tuple[str, str]:
    """Split a /help line at the description column: ("syntax part", "description part").
    The description starts at _DESC_COL only when the syntax part ends before it."""
    if len(line) > _DESC_COL and line[_DESC_COL - 1] == " " and line[_DESC_COL] != " ":
        return line[:_DESC_COL].strip(), line[_DESC_COL:].strip()
    return line.strip(), ""


def parse_help(text: str) -> list[HelpOption]:
    opts: list[HelpOption] = []
    cur: HelpOption | None = None
    in_opts = False
    in_preamble = False  # "Syntax:" block before the list explains the notation, not options
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.startswith("Examples:") or line.startswith("Usage:") and in_opts:
            break
        if line.startswith("Syntax:") and not in_opts:
            in_preamble = True
            continue
        if not line.strip():
            in_preamble = False
            continue
        if in_preamble:
            continue
        body = line[4:] if line.startswith("    ") else None
        if body is not None and not line.startswith("     ") and _OPT_RE.match(body):
            in_opts = True
            m = _OPT_RE.match(body)
            syntax, desc = _split_desc(line)
            p = body[0]
            kind = {"+": "enable", "-": "disable", "/": "value", "[": "toggle"}[p]
            cur = HelpOption(m.group(1), syntax, desc, kind)
            opts.append(cur)
        elif cur is not None and line.startswith(" " * _DESC_COL):
            cur.description = (cur.description + " " + line.strip()).strip()
        elif cur is not None and line.startswith("     "):
            # wrapped syntax; its last line may carry the start of the description
            more, desc = _split_desc(line)
            cur.syntax = cur.syntax + more
            if desc:
                cur.description = (cur.description + " " + desc).strip()
        elif in_opts and not line.startswith(" "):
            cur = None  # section header such as "Syntax:" after the list
    return opts


def parse_buildconfig(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for tok in text.split():
        if "=" in tok:
            k, _, v = tok.partition("=")
            if k.isupper() or k.startswith("WITH_") or k.startswith("CHANNEL_"):
                out[k] = v
    return out


_cache: dict[tuple[str, float], BinaryInfo] = {}


def resolve(binary: str) -> str | None:
    binary = os.path.expanduser(binary.strip())
    if not binary:
        return None
    if os.sep in binary:
        return binary if os.access(binary, os.X_OK) else None
    return shutil.which(binary)


def inspect(binary: str) -> BinaryInfo:
    path = resolve(binary)
    if not path:
        return BinaryInfo(binary, error=f"{binary}: not found or not executable")
    key = (path, os.path.getmtime(path))
    if key in _cache:
        return _cache[key]
    info = BinaryInfo(binary, path=path)
    m = re.search(r"FreeRDP version (\S+)", _run(path, "--version"))
    info.version = m.group(1) if m else "?"
    info.buildconfig = parse_buildconfig(_run(path, "/buildconfig"))
    info.options = parse_help(_run(path, "/help"))
    if not info.options:
        info.error = f"{path}: could not read /help"
    _cache[key] = info
    return info


def detect() -> list[str]:
    return [c for c in CANDIDATES if shutil.which(c)]
