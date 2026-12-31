"""Connection profiles: dataclasses + TOML storage in ~/.config/freerdp3-manager/profiles."""

from __future__ import annotations

import os
import tomllib
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from . import tomlw

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "freerdp3-manager"
PROFILES_DIR = CONFIG_DIR / "profiles"


@dataclass
class Connection:
    host: str = ""
    port: int = 3389
    username: str = ""
    domain: str = ""
    save_password: bool = False
    security: str = ""  # "" (auto) | nla | tls | rdp
    cert: str = ""  # "" (ask) | tofu | ignore | deny
    auth: str = ""  # "" (Kerberos, then NTLM) | ntlm | kerberos


@dataclass
class Display:
    fullscreen: bool = False
    size: str = "1920x1080"  # WxH, NN% or "" (client default)
    workarea: bool = False  # +workarea: whole work area, overrides size
    dynamic_resolution: bool = True
    multimon: bool = False
    monitors: str = ""  # "0,1"
    scale: int = 100  # 100 | 140 | 180
    scale_desktop: int = 0  # /scale-desktop:100..500, 0 = not set (client decides)
    sdl_info: bool = False  # +sdl-info: FreeRDP's own stats overlay from the start (sdl-freerdp3 3.34+)


@dataclass
class Graphics:
    preset: str = "quality"  # see cmdline.GFX_PRESETS
    gfx_custom: str = ""  # used when preset == "custom", e.g. "AVC444,progressive"
    network: str = "auto"
    hw_decode: bool = False  # /gdi:hw: H.264 decoding through FFmpeg VA-API (needs WITH_FFMPEG_HWACCEL=ON)


@dataclass
class Transport:
    multitransport: bool = True  # RDP-UDP (needs a build with WITH_RDPEUDP=ON)
    auto_reconnect: bool = True
    reconnect_retries: int = 20
    timeout_ms: int = 5000  # /timeout; 0 = client default (9 s ack / 15 s connect)


@dataclass
class Redirect:
    clipboard: bool = True
    audio: str = "local"  # local | server | off
    microphone: bool = False
    home_drive: bool = False
    drives: list[str] = field(default_factory=list)  # "name=/path"


@dataclass
class Advanced:
    binary: str = "sdl-freerdp3"
    title: str = ""  # template, see cmdline.TITLE_FIELDS; "" = cmdline.DEFAULT_TITLE
    overlay: bool = True  # always-on-top statistics window while connected
    log_level: str = "INFO"
    verbose_transport_log: bool = False
    extra_args: list[str] = field(default_factory=list)  # one raw argument per item


SECTIONS: dict[str, type] = {
    "connection": Connection,
    "display": Display,
    "graphics": Graphics,
    "transport": Transport,
    "redirect": Redirect,
    "advanced": Advanced,
}


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


@dataclass
class Profile:
    name: str = "New connection"
    id: str = field(default_factory=_new_id)
    connection: Connection = field(default_factory=Connection)
    display: Display = field(default_factory=Display)
    graphics: Graphics = field(default_factory=Graphics)
    transport: Transport = field(default_factory=Transport)
    redirect: Redirect = field(default_factory=Redirect)
    advanced: Advanced = field(default_factory=Advanced)

    @property
    def path(self) -> Path:
        return PROFILES_DIR / f"{self.id}.toml"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Profile":
        kw: dict = {"name": str(d.get("name") or "Unnamed"), "id": str(d.get("id") or _new_id())}
        for sec, typ in SECTIONS.items():
            raw = d.get(sec) or {}
            allowed = {f.name: f for f in fields(typ)}
            vals = {}
            defaults = typ()
            for k, v in raw.items():
                if k not in allowed:
                    continue
                want = type(getattr(defaults, k))
                if want is list:
                    v = [str(x) for x in v] if isinstance(v, list) else []
                elif want is bool:
                    v = bool(v)
                elif want is int:
                    try:
                        v = int(v)
                    except (TypeError, ValueError):
                        continue
                else:
                    v = str(v)
                vals[k] = v
            kw[sec] = typ(**vals)
        return cls(**kw)

    def clone(self, name: str | None = None) -> "Profile":
        d = self.to_dict()
        d["id"] = _new_id()
        d["name"] = name or f"{self.name} (copy)"
        return Profile.from_dict(d)

    def save(self) -> None:
        PROFILES_DIR.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".toml.tmp")
        tmp.write_text(tomlw.dumps(self.to_dict()), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)

    def delete(self) -> None:
        self.path.unlink(missing_ok=True)


def load_all() -> tuple[list[Profile], list[str]]:
    """Return (profiles sorted by name, error messages for unreadable files)."""
    profiles: list[Profile] = []
    errors: list[str] = []
    if PROFILES_DIR.is_dir():
        for p in PROFILES_DIR.glob("*.toml"):
            try:
                with p.open("rb") as fh:
                    prof = Profile.from_dict(tomllib.load(fh))
                prof.id = p.stem  # file name is the source of truth
                profiles.append(prof)
            except Exception as e:  # noqa: BLE001 - report and continue
                errors.append(f"{p.name}: {e}")
    profiles.sort(key=lambda x: x.name.casefold())
    return profiles, errors
