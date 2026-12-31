"""Profile <-> FreeRDP argument list.

Arguments are produced as a plain list (one argument per item) and handed to the
client through `/args-from:stdin`, so no shell quoting is involved and the
password never appears in the process list.
"""

from __future__ import annotations

import shlex

from .binaries import BinaryInfo
from .profile import Profile

PASSWORD_MASK = "********"

# Verified against the 3.33.1 parser: a bare "/gfx" turns all codecs OFF, while
# omitting /gfx keeps H264 + AVC444 + RFX enabled and lets the server choose.
GFX_PRESETS: dict[str, tuple[str, list[str] | None]] = {
    "quality": ("Quality: AVC444 (sharp text and color)", ["/gfx:AVC444"]),
    # HEVC does not count as a "picked codec" in FreeRDP's /gfx parser: AVC444 is named so the
    # fallback for servers without HEVC is AVC444, not the whole default set.
    "hevc": ("HEVC: H.265 4:4:4, AVC444 fallback (GPU servers)", ["/gfx:AVC444,HEVC"]),
    "balanced": ("Balanced: server decides (no /gfx)", []),
    "text": ("Text / save server CPU: progressive RFX", ["/gfx:progressive"]),
    "custom": ("Custom /gfx:… string", None),
}

NETWORK_TYPES = ["auto", "lan", "broadband-high", "wan", "broadband", "broadband-low", "modem"]
SECURITY = {"": "auto", "nla": "NLA", "tls": "TLS", "rdp": "RDP (legacy)"}
CERT = {"": "ask", "tofu": "trust on first use (tofu)", "ignore": "ignore", "deny": "deny unknown"}
AUTH = {
    "": "auto (Kerberos, then NTLM)",
    "ntlm": "NTLM only (no domain/Kerberos)",
    "kerberos": "Kerberos only",
}
# WinPR Negotiate has three mechanisms: ntlm, kerberos and u2u (Kerberos user-to-user,
# on by default, uses the Kerberos package too) -> "!kerberos" alone still runs Kerberos.
AUTH_ARGS = {"ntlm": "/auth-pkg-list:!kerberos,!u2u", "kerberos": "/auth-pkg-list:!ntlm"}
AUDIO = {"local": "on this computer", "server": "on the server", "off": "off"}
LOG_LEVELS = ["OFF", "FATAL", "ERROR", "WARN", "INFO", "DEBUG", "TRACE"]
# Always on: UDP offer/decline, GFX version and per-frame codecs. The manager's status line and the
# statistics window are built from these lines; per-frame lines are collapsed into 5 s summaries.
DIAG_FILTERS = ("com.freerdp.core.multitransport:DEBUG,com.freerdp.channels.rdpgfx.client:DEBUG,"
                "com.freerdp.codec:INFO")  # codec: "Using vaapi … for accelerated H264 decoding"
# Checkbox "verbose log": adds security negotiation and network autodetect.
VERBOSE_FILTERS = DIAG_FILTERS + ",com.freerdp.core.autodetect:DEBUG,com.freerdp.core.nego:DEBUG"


# Options seen in real-world command lines that do nothing useful with FreeRDP 3.
USELESS_ARGS = {
    "async-update": "forced off in FreeRDP 3 (FreeRDP issue 10153), safe to remove",
}
# Values equal to the client default: dropped on import.
DEFAULT_ARGS = {"/bpp:32"}
# Windows "Scale" steps (Settings → Display); the protocol accepts any value 100..500.
# FreeRDP defaults (3.33/3.34, checked in libfreerdp3 and the client sources):
DEFAULT_ACK_TIMEOUT_MS = 9000       # FreeRDP_TcpAckTimeout: TCP_USER_TIMEOUT, activation wait, stalled writes
DEFAULT_CONNECT_TIMEOUT_MS = 15000  # FreeRDP_TcpConnectTimeout: TCP connect; also the pause between
                                    # auto-reconnect attempts in sdl-freerdp3 and xfreerdp3
KEEPALIVE_IDLE_S = 5                # FreeRDP_TcpKeepAliveDelay (+ probes every 2 s)


def reconnect_summary(timeout_ms: int, auto_reconnect: bool, retries: int) -> str:
    """Human-readable effect of /timeout + auto-reconnect settings (for the editor hint)."""
    ack = (timeout_ms or DEFAULT_ACK_TIMEOUT_MS) / 1000
    conn = (timeout_ms or DEFAULT_CONNECT_TIMEOUT_MS) / 1000
    idle = max(ack, KEEPALIVE_IDLE_S + 2)
    parts = [f"A dropped link is noticed in ~{ack:g} s while sending data, ~{idle:g} s when idle."]
    if auto_reconnect:
        first = "First attempt at once, then a"
        if retries:
            lo, hi = retries * conn / 60, retries * 2 * conn / 60
            span = f"{retries} attempts ≈ {lo:.1f}–{hi:.1f} min (if the server is silent, each waits up to {conn:g} s)"
        else:
            span = "unlimited attempts"
        parts.append(f"{first} {conn:g} s pause between attempts; {span}.")
    else:
        parts.append("Auto-reconnect is off: the window closes when the link drops.")
    return " ".join(parts)


SCALE_DESKTOP_STEPS = (100, 125, 150, 175, 200, 225, 250, 300, 350, 400, 450, 500)

DEFAULT_TITLE = "RDP: {name} · {host} · {gfx} · {auth} · {transport}"
TITLE_FIELDS = {
    "name": "profile name",
    "host": "server",
    "user": "user",
    "size": "size / fullscreen",
    "gfx": "picture mode",
    "auth": "authentication",
    "transport": "TCP or TCP+UDP (per settings and build)",
    "version": "FreeRDP version",
}
_GFX_SHORT = {"quality": "AVC444", "hevc": "HEVC", "balanced": "GFX auto", "text": "progressive"}
_AUTH_SHORT = {"": "NLA auto", "ntlm": "NTLM", "kerberos": "Kerberos"}


class _Keep(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def title_for(profile: Profile, info: BinaryInfo | None) -> str:
    c, d, g, t = profile.connection, profile.display, profile.graphics, profile.transport
    udp = t.multitransport and (info is None or info.build_flag("WITH_RDPEUDP") != "OFF")
    values = _Keep(
        name=profile.name,
        host=c.host + (f":{c.port}" if c.port and c.port != 3389 else ""),
        user=(c.domain + "\\" if c.domain else "") + c.username,
        size="fullscreen" if d.fullscreen else (d.size or "auto"),
        gfx=_GFX_SHORT.get(g.preset) or f"gfx:{g.gfx_custom or '?'}",
        auth=_AUTH_SHORT.get(c.auth, c.auth),
        transport="TCP+UDP" if udp else "TCP",
        version=info.version if info else "?",
    )
    template = profile.advanced.title.strip() or DEFAULT_TITLE
    try:
        return template.format_map(values)
    except (ValueError, IndexError):
        return template  # unbalanced braces etc.: use as plain text


def build(profile: Profile, info: BinaryInfo | None, password: str | None) -> tuple[list[str], list[str]]:
    """Return (arguments without the binary itself, warnings)."""
    args: list[str] = []
    warnings: list[str] = []
    known = info is not None and bool(info.options)
    # An option given explicitly in extra_args overrides the one generated from the form.
    overridden = {option_name(x) for x in profile.advanced.extra_args if x.strip() and not x.strip().startswith("#")}

    def add(opt: str, arg: str) -> None:
        if opt in overridden:
            warnings.append(f"{arg}: replaced by the value from “Extra arguments”")
            return
        if known and not info.has(opt):
            warnings.append(f"{arg}: option “{opt}” is not supported by {info.path}, skipped")
            return
        args.append(arg)

    c, d, g, t, r, a = (profile.connection, profile.display, profile.graphics,
                        profile.transport, profile.redirect, profile.advanced)

    if not c.host.strip():
        warnings.append("No server specified")
    else:
        args.append(f"/v:{c.host.strip()}")
    if c.port and c.port != 3389:
        add("port", f"/port:{c.port}")
    if c.username:
        args.append(f"/u:{c.username}")
    if c.domain:
        args.append(f"/d:{c.domain}")
    if password is not None:
        args.append(f"/p:{password}")
    if c.security:
        add("sec", f"/sec:{c.security}")
    if c.cert:
        add("cert", f"/cert:{c.cert}")
    if c.auth in AUTH_ARGS:
        add("auth-pkg-list", AUTH_ARGS[c.auth])

    # display
    if d.fullscreen:
        add("f", "+f")
    elif d.workarea:
        add("workarea", "+workarea")
    elif d.size.strip():
        add("size", f"/size:{d.size.strip()}")
    if d.dynamic_resolution:
        add("dynamic-resolution", "+dynamic-resolution")
    if d.multimon:
        add("multimon", "/multimon")
    if d.monitors.strip():
        add("monitors", f"/monitors:{d.monitors.strip()}")
    if d.scale and d.scale != 100:
        add("scale", f"/scale:{d.scale}")
    if d.sdl_info:
        add("sdl-info", "+sdl-info")
    if d.scale_desktop:
        if 100 <= d.scale_desktop <= 500:
            add("scale-desktop", f"/scale-desktop:{d.scale_desktop}")
        else:
            warnings.append(f"Desktop scale {d.scale_desktop}%: allowed 100–500, skipped")

    # graphics
    preset = GFX_PRESETS.get(g.preset)
    if g.preset == "custom":
        if g.gfx_custom.strip():
            add("gfx", f"/gfx:{g.gfx_custom.strip()}")
        else:
            warnings.append("Empty /gfx: string, using the default behavior")
    elif g.preset == "hevc" and info and info.build_flag("WITH_GFX_AZURE") != "ON":
        # the client would reject the unknown /gfx:HEVC and not start at all
        add("gfx", "/gfx:AVC444")
        warnings.append("HEVC: the client is built without WITH_GFX_AZURE, using AVC444")
    elif preset:
        for arg in preset[1] or []:
            add("gfx", arg)
    if g.hw_decode:
        # 3.34 enables the FFmpeg hardware decoder only when SoftwareGdi is off (libfreerdp/gdi/gfx.c)
        add("gdi", "/gdi:hw")
        if info and info.build_flag("WITH_FFMPEG_HWACCEL") == "OFF":
            warnings.append("Hardware decoding is on, but the binary was built with "
                            "WITH_FFMPEG_HWACCEL=OFF, the CPU will decode")
    if g.network and g.network != "auto":
        add("network", f"/network:{g.network}")

    # transport
    if not t.multitransport:
        add("multitransport", "-multitransport")
    elif info and info.build_flag("WITH_RDPEUDP") == "OFF":
        warnings.append("UDP is on in the profile, but the binary was built with WITH_RDPEUDP=OFF, TCP only")
    if t.auto_reconnect:
        add("auto-reconnect", "+auto-reconnect")
        add("auto-reconnect-max-retries", f"/auto-reconnect-max-retries:{t.reconnect_retries}")
    if t.timeout_ms > 0:
        add("timeout", f"/timeout:{t.timeout_ms}")

    # redirection
    if not r.clipboard:
        add("clipboard", "-clipboard")
    if r.audio == "local":
        add("sound", "/sound")
    elif r.audio == "server":
        add("audio-mode", "/audio-mode:server")
    elif r.audio == "off":
        add("audio-mode", "/audio-mode:none")
    if r.microphone:
        add("microphone", "/microphone")
    if r.home_drive:
        add("home-drive", "+home-drive")
    for item in r.drives:
        name, sep, path = item.partition("=")
        if sep and name.strip() and path.strip():
            add("drive", f"/drive:{name.strip()},{path.strip()}")
        elif item.strip():
            warnings.append(f"Drive “{item}”: expected name=/path")

    # advanced
    add("t", f"/t:{title_for(profile, info)}")
    if a.log_level and a.log_level != "INFO":
        add("log-level", f"/log-level:{a.log_level}")
    add("log-filters", f"/log-filters:{VERBOSE_FILTERS if a.verbose_transport_log else DIAG_FILTERS}")
    for extra in a.extra_args:
        extra = extra.strip()
        if extra and not extra.startswith("#"):
            args.append(extra)

    for extra in a.extra_args:
        name = option_name(extra)
        if name in USELESS_ARGS and not extra.strip().startswith("#"):
            warnings.append(f"{extra.strip()}: {USELESS_ARGS[name]}")
    for arg in args:
        if "\n" in arg or "\r" in arg:
            warnings.append(f"An argument containing a newline cannot be passed: {arg!r}")
    return args, warnings


def option_name(arg: str) -> str:
    """'/sound:sys:pulse' -> 'sound', '+f' -> 'f', '-clipboard' -> 'clipboard'."""
    return arg.strip().lstrip("/+-").split(":", 1)[0].lower()


def preview(binary: str, args: list[str]) -> str:
    """Shell-quoted command for display/copy (password already masked by caller)."""
    return shlex.join([binary, *args])


def import_command(text: str, profile: Profile) -> tuple[Profile, str | None, list[str]]:
    """Fill a profile from an existing command line.

    Returns (profile, password or None, notes). Unknown arguments go to extra_args.
    """
    tokens = shlex.split(text, comments=False)
    notes: list[str] = []
    password = None
    if tokens and not tokens[0].startswith(("/", "+", "-")):
        profile.advanced.binary = tokens.pop(0)
    c, d, g, t, r, a = (profile.connection, profile.display, profile.graphics,
                        profile.transport, profile.redirect, profile.advanced)
    d.dynamic_resolution = False
    t.auto_reconnect = False
    r.audio = "off"  # no /sound in the source command = no local playback
    extra: list[str] = []
    for tok in tokens:
        key, _, val = tok.partition(":")
        k = key.lower()
        if k == "/v":
            host, _, port = val.rpartition(":") if val.count(":") == 1 else (val, "", "")
            c.host = host or val
            if port.isdigit():
                c.port = int(port)
        elif k == "/port" and val.isdigit():
            c.port = int(val)
        elif k == "/u":
            if "\\" in val:
                c.domain, _, c.username = val.partition("\\")
            else:
                c.username = val
        elif k == "/d":
            c.domain = val
        elif k == "/p":
            password = val
        elif k == "/sec" and val in SECURITY:
            c.security = val
        elif k == "/cert" and val in CERT:
            c.cert = val
        elif k == "/auth-pkg-list" and "!kerberos" in val.split(","):
            c.auth = "ntlm"
        elif k == "/auth-pkg-list" and val in ("!ntlm", "kerberos,!ntlm"):
            c.auth = "kerberos"
        elif k in ("/f", "+f"):
            d.fullscreen = True
        elif k == "/size":
            d.size = val
        elif k in ("+workarea", "/workarea"):
            d.workarea = True
        elif option_name(tok) in USELESS_ARGS:
            notes.append(f"{tok}: {USELESS_ARGS[option_name(tok)]}, not imported")
        elif tok in DEFAULT_ARGS:
            notes.append(f"{tok}: same as the default, not imported")
        elif k in ("+dynamic-resolution", "/dynamic-resolution"):
            d.dynamic_resolution = True
        elif k in ("/multimon", "+multimon"):
            d.multimon = True
        elif k == "/monitors":
            d.monitors = val
        elif k == "/scale" and val.isdigit():
            d.scale = int(val)
        elif k == "/gdi" and val.lower() == "hw":
            g.hw_decode = True
        elif k in ("+sdl-info", "/sdl-info"):
            d.sdl_info = True
        elif k == "/scale-desktop" and val.isdigit():
            d.scale_desktop = int(val)
        elif k == "/gfx":
            low = val.lower().removesuffix(":on")
            if low == "avc444":
                g.preset = "quality"
            elif low.replace(" ", "") in ("avc444,hevc", "hevc,avc444"):
                g.preset = "hevc"
            elif low == "progressive":
                g.preset = "text"
            elif not val:
                g.preset = "balanced"
                notes.append("A bare /gfx disabled all codecs, replaced with the “Balanced” mode (no /gfx)")
            else:
                g.preset, g.gfx_custom = "custom", val
        elif k == "/network":
            g.network = val
        elif k == "-multitransport":
            t.multitransport = False
        elif k in ("+auto-reconnect", "/auto-reconnect"):
            t.auto_reconnect = True
        elif k == "/auto-reconnect-max-retries" and val.isdigit():
            t.reconnect_retries = int(val)
        elif k == "/timeout" and val.isdigit():
            t.timeout_ms = int(val)
        elif k == "-clipboard":
            r.clipboard = False
        elif k in ("+clipboard", "/clipboard") and not val:
            r.clipboard = True
        elif k == "/sound":
            r.audio = "local"
            if val:
                extra.append(tok)
        elif k == "/audio-mode":
            r.audio = {"server": "server", "1": "server", "none": "off", "2": "off"}.get(val, "local")
        elif k == "/microphone":
            r.microphone = True
            if val:
                extra.append(tok)
        elif k in ("+home-drive", "/home-drive"):
            r.home_drive = True
        elif k == "/drive" and "," in val:
            name, _, path = val.partition(",")
            r.drives.append(f"{name}={path}")
        elif k == "/t":
            a.title = val
        elif k == "/log-level":
            a.log_level = val.upper()
        else:
            extra.append(tok)
    if extra:
        a.extra_args = extra
        notes.append(f"Moved to “Extra arguments”: {len(extra)}")
    return profile, password, notes
