"""Running a FreeRDP client: QProcess + arguments over stdin + log diagnostics."""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from collections import Counter
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

from .stats import session_state_path

LOG_DIR = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "freerdp3-manager" / "logs"
KEEP_LOGS = 30  # per profile


def exit_meaning(code: int, errinfo: str = "", cancelled: bool = False) -> str:
    """sdl-freerdp3 returns 1 both for ERRINFO_RPC_INITIATED_DISCONNECT and for a plain end of the
    event loop without any error info (sdl_run() -> 1). Only the log tells them apart."""
    if code == 1 and errinfo != "ERRINFO_RPC_INITIATED_DISCONNECT":
        return "closed by user" if cancelled else "session ended, server gave no reason"
    return EXIT_CODES.get(code, "")


def _slug(name: str) -> str:
    s = re.sub(r"[^\w.-]+", "_", name, flags=re.UNICODE).strip("_")
    return s[:40] or "profile"


_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

# Messages as printed by FreeRDP 3.33.1 (with the verbose log filters).
# multitransport: "Initiate Multitransport Request: requestId 7, protocol 0x0001"
#                 "declining UDP, built without -DWITH_RDPEUDP=ON"
MT_REQUEST = re.compile(r"Initiate Multitransport Request: requestId \d+, protocol (0x[0-9a-fA-F]+)")
MT_DECLINED = re.compile(r"declining UDP(?:, (.*))?")
MT_PROTOCOLS = {"0x0001": "UDP-R (reliable)", "0x0002": "UDP-L (lossy)"}
# 3.34: "RDP-UDP connected, protocol version 0x0101, MTU 1232"
#       "UDP multitransport tunnel ready (RDP-UDP version 0x0101)"
MT_CONNECTED = re.compile(r"RDP-UDP connected, protocol version (0x[0-9a-fA-F]+), MTU (\d+)")
MT_READY = re.compile(r"UDP multitransport tunnel ready")
# codec (3.34, /gdi:hw): "Using vaapi [/dev/dri/renderD128|VA-API NVDEC driver [direct backend]] for
# accelerated H264 decoding"; failures fall back to software and say so.
HW_USING = re.compile(r"Using (\w+) \[([^|]*)\|(.*)\] for accelerated (H264|HEVC) decoding")
# FreeRDP prints the VA vendor string only when built with the deprecated WITH_VAAPI, otherwise
# "UNKNOWN": fall back to the PCI vendor of the render node.
PCI_VENDORS = {"0x10de": "NVIDIA", "0x8086": "Intel", "0x1002": "AMD", "0x1af4": "virtio"}


def _gpu_vendor(device: str, va_vendor: str) -> str:
    if va_vendor and va_vendor.upper() != "UNKNOWN":
        return "NVIDIA NVDEC" if "NVDEC" in va_vendor else re.sub(r"\s*\[.*", "", va_vendor)
    node = os.path.basename(device.strip())
    try:
        pci = Path(f"/sys/class/drm/{node}/device/vendor").read_text().strip().lower()
    except OSError:
        return node or "?"
    return PCI_VENDORS.get(pci, f"PCI {pci}")


HW_INIT_FAIL = re.compile(r"Could not initialize hardware decoder for (\S+), falling back to software: (.*)")
HW_DIM_FAIL = re.compile(r"Hardware decoder does not support (\d+x\d+), falling back to software")
MT_OTHER = re.compile(r"(?i)com\.freerdp\.core\.(multitransport|rdpudp)|rdpeudp")
# rdpgfx: "RecvCapsConfirmPdu: version: RDPGFX_CAPVERSION_106 [0x000A0600] flags: 0x00000002"
GFX_CAPS = re.compile(r"RecvCapsConfirmPdu: version: RDPGFX_CAPVERSION_(\w+) \[\w+\] flags: (?:\{[^}]*\}\[)?(0x[0-9a-fA-F]+)")
# rdpgfx: "logSurfaceCommand]: Got GFX RDPGFX_CODECID_CLEARCODEC" — hundreds per second
GFX_CMD = re.compile(r"logSurfaceCommand\]: Got GFX RDPGFX_CODECID_(\w+)")
GFX_NAMES = {
    "CLEARCODEC": "ClearCodec", "CAPROGRESSIVE": "Progressive", "UNCOMPRESSED": "Uncompressed",
    "PLANAR": "Planar", "AVC420": "AVC420", "AVC444": "AVC444", "AVC444v2": "AVC444v2",
    "ALPHA": "Alpha", "CAVIDEO": "RemoteFX", "HEVC420": "HEVC420", "HEVC444": "HEVC444",
}
# Routine rdpgfx bookkeeping, emitted in bursts (hundreds on a resolution change):
# counted into the same summary instead of being logged line by line.
GFX_NOISE = {
    "rdpgfx_recv_evict_cache_entry_pdu": "cache evicted",
    "rdpgfx_recv_delete_encoding_context_pdu": "contexts closed",
    "rdpgfx_recv_cache_import_reply_pdu": "cache import",
    "rdpgfx_recv_solid_fill_pdu": "solid fills",
    "rdpgfx_recv_surface_to_surface_pdu": "surface copies",
    "rdpgfx_recv_surface_to_cache_pdu": "to cache",
    "rdpgfx_recv_cache_to_surface_pdu": "from cache",
}
GFX_NOISE_RE = re.compile(r"\[(" + "|".join(GFX_NOISE) + r")\]")
GFX_RESET = re.compile(r"RecvResetGraphicsPdu: width: (\d+) height: (\d+)")
GFX_SUMMARY_SEC = 5
# INFO line printed by the common client once the server confirms the logon.
CONNECTED = re.compile(r"client_common_save_session_info\]: Logon Info|CONNECTION_STATE_ACTIVE\b")
# NLA tries Kerberos first; without a domain/KDC it fails and falls back to NTLM.
KRB_FALLBACK = re.compile(r"com\.winpr\.sspi\.Kerberos.*(not found in Kerberos database|Cannot find KDC|Cannot contact any KDC|Cannot resolve)")
# ERRCONNECT_CONNECT_CANCELLED = window closed / disconnect by the user: not an error.
ERRINFO_RE = re.compile(r"\b(ERRINFO_\w+) \(0x[0-9A-Fa-f]+\)")
CONNECT_ERROR = re.compile(r"\b(ERRCONNECT_(?!CONNECT_CANCELLED)\w+|ERRINFO_\w+|STATUS_LOGON_FAILURE|STATUS_ACCOUNT_\w+)\b")

# Client exit codes (freerdp client_common exit code enum, 3.x).
EXIT_CODES = {
    0: "success", 1: "disconnected on the server (by an administrator or from another session)", 2: "logged off", 3: "idle timeout",
    4: "logon timeout", 5: "session taken over by another connection", 6: "server out of memory",
    7: "server denied the connection", 9: "no remote logon rights", 10: "fresh credentials required",
    11: "disconnected by user", 128: "argument error", 130: "protocol error",
    131: "connection failed", 132: "authentication error", 133: "security negotiation error",
    134: "wrong user name or password", 135: "account locked out", 139: "DNS error",
    140: "name not found in DNS", 141: "could not connect", 143: "TLS error",
    144: "insufficient rights", 145: "closed by user", 147: "transport error",
    148: "password expired", 149: "password must be changed",
}
LEVEL = re.compile(r"\[(TRACE|DEBUG|INFO|WARN|ERROR|FATAL)\]")


class Session(QObject):
    """One running client process for one profile."""

    line = Signal(str, str)  # text, level
    state_changed = Signal(str)
    diagnostics_changed = Signal()

    def __init__(self, profile_id: str, parent: QObject | None = None):
        super().__init__(parent)
        self.profile_id = profile_id
        self.proc: QProcess | None = None
        self.state = "idle"
        self.exit_code: int | None = None
        self.udp_state = ""  # human readable multitransport outcome
        self.udp_mtu = ""
        self.udp_proto = ""
        self.decode_state = ""  # "" until the first H.264 frame or a decoder message
        self.errinfo = ""  # last "ERRINFO_…" the server sent (logged by rdp_print_errinfo)
        self.cancelled = False  # ERRCONNECT_CONNECT_CANCELLED: window closed / hotkey / SIGTERM
        self.exit_meaning = ""
        self.decode_hw: bool | None = None
        self.gfx_version = ""
        self.gfx_total: Counter[str] = Counter()
        self._gfx_window: Counter[str] = Counter()
        self._gfx_other: Counter[str] = Counter()
        self.gfx_recent: Counter[str] = Counter()  # last summary window
        self.resolution = ""
        self._state_path: Path | None = None
        self._gfx_timer = QTimer(self)
        self._gfx_timer.setInterval(GFX_SUMMARY_SEC * 1000)
        self._gfx_timer.timeout.connect(self._flush_gfx)
        self.error_count = 0
        self.last_error = ""
        self.krb_fallback = False
        self._buf = b""
        self._args: list[str] = []
        self._pending_restart: tuple[str, list[str]] | None = None

    # -- lifecycle -------------------------------------------------------
    def start(self, binary: str, args: list[str], name: str = "", header: str = "") -> None:
        if self.running:
            self._pending_restart = (binary, args, name, header)
            self.stop()
            return
        self.log_path: Path | None = None
        self.udp_state = ""
        self.udp_mtu = ""
        self.udp_proto = ""
        self.decode_state = ""
        self.decode_hw = None
        self.errinfo = ""
        self.cancelled = False
        self.exit_meaning = ""
        self.gfx_version = ""
        self.gfx_total.clear()
        self._gfx_window.clear()
        self._gfx_other.clear()
        self.gfx_recent.clear()
        self.resolution = ""
        self._gfx_timer.start()
        self.error_count = 0
        self.last_error = ""
        self.krb_fallback = False
        self.exit_code = None
        self._buf = b""
        self._args = args
        self._open_log(name, header)
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("LC_ALL", env.value("LC_ALL", "C.UTF-8"))
        self.proc.setProcessEnvironment(env)
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.started.connect(self._send_args)
        self.proc.finished.connect(self._finished)
        self.proc.errorOccurred.connect(self._error)
        self._set_state("starting")
        self.line.emit(f"$ {binary} /args-from:stdin   ({len(args)} arguments)", "INFO")
        # FreeRDP's console log puts INFO on stdout, which libc fully buffers when it is
        # a pipe: those lines would arrive only at exit. stdbuf makes it line-buffered
        # (it execs the client, so processId() is still the client's pid).
        stdbuf = shutil.which("stdbuf")
        if stdbuf:
            self.proc.start(stdbuf, ["-oL", "-eL", binary, "/args-from:stdin"])
        else:
            self.proc.start(binary, ["/args-from:stdin"])

    def stop(self) -> None:
        if not self.running:
            return
        self._set_state("stopping")
        self.proc.terminate()
        proc = self.proc
        QTimer.singleShot(3000, lambda: proc.state() != QProcess.ProcessState.NotRunning and proc.kill())

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.state() != QProcess.ProcessState.NotRunning

    # -- internals ---------------------------------------------------------
    def _send_args(self) -> None:
        payload = "".join(a + "\n" for a in self._args).encode()
        self._args = []  # do not keep the password around longer than needed
        self.proc.write(payload)
        self.proc.closeWriteChannel()
        self._set_state("running")

    def _read(self) -> None:
        self._buf += bytes(self.proc.readAllStandardOutput())
        *lines, self._buf = self._buf.split(b"\n")
        for raw in lines:
            self._handle(raw.decode(errors="replace"))

    def _handle(self, text: str) -> None:
        text = _ANSI.sub("", text).rstrip()
        if not text:
            return
        m = LEVEL.search(text)
        level = m.group(1) if m else "INFO"
        if KRB_FALLBACK.search(text):
            level = "WARN"  # expected fallback, not a failure
            if not self.krb_fallback:
                self.krb_fallback = True
                self.diagnostics_changed.emit()
        if m := ERRINFO_RE.search(text):
            self.errinfo = m.group(1)
        if "ERRCONNECT_CONNECT_CANCELLED" in text:
            self.cancelled = True
            level = "INFO"  # window closed / disconnect by the user
        if level in ("ERROR", "FATAL"):
            self.error_count += 1
        changed = False
        if m := GFX_CMD.search(text):
            # collapsed: counted here, summarised every GFX_SUMMARY_SEC seconds
            codec = GFX_NAMES.get(m.group(1), m.group(1))
            self.gfx_total[codec] += 1
            self._gfx_window[codec] += 1
            if not self.decode_state and codec.startswith(("AVC", "HEVC")):
                # the decoder logs "Using vaapi…" only when it goes to the GPU
                self.decode_state, self.decode_hw = "CPU", False
                self.diagnostics_changed.emit()
            return
        if m := GFX_NOISE_RE.search(text):
            self._gfx_other[GFX_NOISE[m.group(1)]] += 1
            return
        if m := GFX_RESET.search(text):
            self.resolution = f"{m.group(1)}×{m.group(2)}"
            changed = True
        if m := GFX_CAPS.search(text):
            ver = m.group(1)
            self.gfx_version = (ver[:-1] + "." + ver[-1]) if len(ver) >= 2 and ver.isdigit() else ver
            flags = int(m.group(2), 16)
            if flags & 0x20:
                self.gfx_version += " (AVC disabled by server)"
            changed = True
        if m := HW_USING.search(text):
            vendor = _gpu_vendor(m.group(2), m.group(3))
            self.decode_state = f"GPU ({m.group(1).upper()}, {vendor})"
            self.decode_hw = True
            changed = True
        elif m := HW_INIT_FAIL.search(text):
            self.decode_state = f"CPU — VA-API failed to start ({m.group(2).strip()})"
            self.decode_hw = False
            level = "WARN"
            changed = True
        elif m := HW_DIM_FAIL.search(text):
            self.decode_state = f"CPU — GPU cannot decode {m.group(1)}"
            self.decode_hw = False
            level = "WARN"
            changed = True
        if m := MT_CONNECTED.search(text):
            self.udp_mtu = m.group(2)
            self.udp_state = f"handshake RDP-UDP, MTU {self.udp_mtu}"
            changed = True
        elif MT_READY.search(text):
            mtu = f", MTU {self.udp_mtu}" if self.udp_mtu else ""
            self.udp_state = f"established ({self.udp_proto or 'UDP'}{mtu})"
            changed = True
        elif m := MT_REQUEST.search(text):
            self.udp_proto = {"0x0001": "UDP-R", "0x0002": "UDP-L"}.get(m.group(1).lower(), m.group(1))
            self.udp_state = f"offered by server: {MT_PROTOCOLS.get(m.group(1).lower(), m.group(1))}"
            changed = True
        elif m := MT_DECLINED.search(text):
            why = m.group(1) or ""
            self.udp_state = ("rejected: client built without RDPEUDP" if "WITH_RDPEUDP" in why
                              else f"rejected by client {why}".strip())
            level = "WARN"
            changed = True
        elif (MT_OTHER.search(text) and not self.udp_state.startswith(("rejected", "established"))
              and not self.udp_state.startswith("handshake")):
            self.udp_state = self.udp_state or "multitransport messages present (see log)"
            changed = True
        err = CONNECT_ERROR.search(text)
        if err and self.state in ("running", "connected", "starting"):
            self.last_error = err.group(1)
            self._set_state("failed")
        elif self.state == "running" and CONNECTED.search(text):
            self._set_state("connected")
        self._write_log(text)
        self.line.emit(text, level)
        if changed:
            self._write_state()
        if changed or level in ("ERROR", "FATAL"):
            self.diagnostics_changed.emit()

    def _flush_gfx(self) -> None:
        self.gfx_recent = Counter(self._gfx_window)
        if not self._gfx_window and not self._gfx_other:
            self._write_state()  # "idle" window: nothing redrawn
            return
        total = sum(self._gfx_window.values())
        parts = ", ".join(f"{k} {v}" for k, v in self._gfx_window.most_common())
        msg = f"[GFX in {GFX_SUMMARY_SEC} s] {total} updates" + (f": {parts}" if parts else "")
        if self._gfx_other:
            msg += " | " + ", ".join(f"{k} {v}" for k, v in self._gfx_other.most_common())
        self._gfx_window.clear()
        self._gfx_other.clear()
        self._write_state()
        self._write_log(msg)
        self.line.emit(msg, "DEBUG")
        self.diagnostics_changed.emit()

    def gfx_share(self) -> str:
        total = sum(self.gfx_total.values())
        if not total:
            return ""
        return ", ".join(f"{k} {100 * v / total:.0f}%" for k, v in self.gfx_total.most_common(4))

    def _finished(self, code: int, status: QProcess.ExitStatus) -> None:
        if self._buf:
            self._handle(self._buf.decode(errors="replace"))
            self._buf = b""
        self._flush_gfx()
        self._gfx_timer.stop()
        if self._state_path is not None:
            self._state_path.unlink(missing_ok=True)
            self._state_path = None
        self.exit_code = code
        how = "crashed" if status == QProcess.ExitStatus.CrashExit else "exited"
        meaning = exit_meaning(code, self.errinfo, self.cancelled)
        self.exit_meaning = meaning
        msg = f"— process {how}, code {code} (0x{code:x}){' — ' + meaning if meaning else ''}"
        self._write_log(msg)
        self.line.emit(msg, "WARN" if code else "INFO")
        self._set_state("finished")
        self._close_log()
        if self._pending_restart:
            binary, args, name, header = self._pending_restart
            self._pending_restart = None
            QTimer.singleShot(300, lambda: self.start(binary, args, name, header))

    def _error(self, err: QProcess.ProcessError) -> None:
        if err == QProcess.ProcessError.FailedToStart:
            self.line.emit(f"Failed to start: {self.proc.errorString()}", "ERROR")
            self.error_count += 1
            self._set_state("finished")
            self._pending_restart = None

    # -- log file ------------------------------------------------------------
    def _open_log(self, name: str, header: str) -> None:
        self._close_log()
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            slug = _slug(name or self.profile_id)
            self.log_path = LOG_DIR / f"{slug}-{time.strftime('%Y%m%d-%H%M%S')}.log"
            self._log_fh = self.log_path.open("w", encoding="utf-8", buffering=1)
            os.chmod(self.log_path, 0o600)
            if header:
                self._log_fh.write(f"# {header}\n")
            old = sorted(LOG_DIR.glob(f"{slug}-*.log"))
            for p in old[:-KEEP_LOGS]:
                p.unlink(missing_ok=True)
        except OSError:
            self._log_fh = None

    def _close_log(self) -> None:
        fh = getattr(self, "_log_fh", None)
        if fh is not None:
            fh.close()
        self._log_fh = None

    def _write_log(self, text: str) -> None:
        fh = getattr(self, "_log_fh", None)
        if fh is not None:
            try:
                fh.write(text + "\n")
            except OSError:
                pass

    def _write_state(self) -> None:
        if not self.running:
            return
        pid = self.proc.processId()
        if not pid:
            return
        if self._state_path is None:
            self._state_path = session_state_path(pid)
        data = {
            "state": self.state,
            "gfx_version": self.gfx_version,
            "resolution": self.resolution,
            "udp_state": self.udp_state,
            "decode_hw": self.decode_hw,
            "gfx_total": dict(self.gfx_total),
            "gfx_recent": dict(self.gfx_recent),
            "window_sec": GFX_SUMMARY_SEC,
        }
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp = self._state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._state_path)
        except OSError:
            pass

    def _set_state(self, state: str) -> None:
        self.state = state
        self.state_changed.emit(state)
        self._write_state()
