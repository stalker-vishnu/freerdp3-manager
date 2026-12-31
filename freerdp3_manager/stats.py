"""Live socket statistics of a running client.

Primary source: the kernel's sock_diag netlink interface (what `ss` uses), queried directly:
one dump costs ~1-2 ms of CPU instead of ~55 ms for `ss -p`, which has to walk /proc of
every process to find owners. The client's sockets are identified by inode from
/proc/<pid>/fd (only that one process). `ss` remains as a fallback.

TCP: RTT, RTT variance, min RTT, retransmits, byte counters -> rates.
UDP: only presence of the client's UDP sockets (no RTT for UDP);
     a UDP socket towards the server port means RDP-UDP is in use.
"""

from __future__ import annotations

import json
import math
import os
import re
import socket
import struct
import subprocess
import time
from dataclasses import dataclass, field

_NUM = r"([0-9.]+)"
_RE = {
    "rtt": re.compile(rf"\brtt:{_NUM}/{_NUM}"),
    "minrtt": re.compile(rf"\bminrtt:{_NUM}"),
    "bytes_received": re.compile(r"\bbytes_received:(\d+)"),
    "bytes_acked": re.compile(r"\bbytes_acked:(\d+)"),
    "bytes_sent": re.compile(r"\bbytes_sent:(\d+)"),
    "bytes_retrans": re.compile(r"\bbytes_retrans:(\d+)"),
    "retrans": re.compile(r"\bretrans:(\d+)/(\d+)"),
    "segs_out": re.compile(r"\bsegs_out:(\d+)"),
}


@dataclass
class TcpSock:
    local: str
    peer: str
    rtt: float = 0.0
    rttvar: float = 0.0
    minrtt: float = 0.0
    rx: int = 0
    tx: int = 0
    retrans_total: int = 0
    segs_out: int = 0


@dataclass
class Snapshot:
    t: float
    tcp: list[TcpSock] = field(default_factory=list)
    udp_peers: list[str] = field(default_factory=list)  # "addr:port" or "*" for unconnected


@dataclass
class Rates:
    transport: str = "—"  # "TCP", "TCP+UDP", "no connection"
    rtt: float | None = None
    rttvar: float | None = None
    minrtt: float | None = None
    rx_bps: float = 0.0
    tx_bps: float = 0.0
    retrans: int = 0
    retrans_pct: float = 0.0
    udp_sockets: int = 0


def _ss(args: list[str]) -> str:
    try:
        return subprocess.run(["ss", *args], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _blocks(text: str):
    """ss -i prints the socket line followed by a tab-indented info line."""
    head = None
    for line in text.splitlines():
        if line.startswith("\t") or line.startswith(" \t"):
            if head is not None:
                yield head, line
                head = None
        else:
            if head is not None:
                yield head, ""
            head = line
    if head is not None:
        yield head, ""


def snapshot(pid: int) -> Snapshot:
    tag = f"pid={pid},"
    snap = Snapshot(time.monotonic())
    for head, info in _blocks(_ss(["-tinpH", "state", "established"])):
        if tag not in head:
            continue
        cols = head.split()
        # Recv-Q Send-Q Local Peer users:(...)
        s = TcpSock(local=cols[2] if len(cols) > 3 else "", peer=cols[3] if len(cols) > 3 else "")
        if m := _RE["rtt"].search(info):
            s.rtt, s.rttvar = float(m.group(1)), float(m.group(2))
        if m := _RE["minrtt"].search(info):
            s.minrtt = float(m.group(1))
        if m := _RE["bytes_received"].search(info):
            s.rx = int(m.group(1))
        m = _RE["bytes_acked"].search(info) or _RE["bytes_sent"].search(info)
        if m:
            s.tx = int(m.group(1))
        if m := _RE["retrans"].search(info):
            s.retrans_total = int(m.group(2))
        if m := _RE["segs_out"].search(info):
            s.segs_out = int(m.group(1))
        snap.tcp.append(s)
    for line in _ss(["-uanpH"]).splitlines():
        if tag in line:
            cols = line.split()
            snap.udp_peers.append(cols[4] if len(cols) > 4 else "*")
    return snap


# --- netlink sock_diag ------------------------------------------------------
_NETLINK_SOCK_DIAG = 4
_SOCK_DIAG_BY_FAMILY = 20
_NLM_F_DUMP_REQ = 0x301  # NLM_F_REQUEST | NLM_F_DUMP
_NLMSG_ERROR, _NLMSG_DONE = 2, 3
_INET_DIAG_INFO = 2
_TCP_ESTABLISHED = 1


def _addr(fam: int, raw: bytes, port: int) -> str:
    ip = socket.inet_ntop(fam, raw[:4] if fam == socket.AF_INET else raw[:16])
    return f"[{ip}]:{port}" if fam == socket.AF_INET6 else f"{ip}:{port}"


def _diag(proto: int, family: int, states: int, want_info: bool, sockid: bytes | None = None):
    """Yield (inode, local, peer, sockid, tcp_info | None).

    sockid=None: dump every socket of proto/family (the kernel walks its whole hash table,
    ~2 ms on a busy machine). With a sockid from an earlier dump: exact lookup of one socket,
    ~0.05 ms; yields nothing if that socket is gone."""
    ext = 1 << (_INET_DIAG_INFO - 1) if want_info else 0
    req = struct.pack("=BBBxI", family, proto, ext, states) + (sockid or bytes(48))
    flags = 0x01 if sockid else _NLM_F_DUMP_REQ  # NLM_F_REQUEST
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, _NETLINK_SOCK_DIAG) as nl:
        nl.send(struct.pack("=IHHII", 16 + len(req), _SOCK_DIAG_BY_FAMILY, flags, 1, 0) + req)
        while True:
            data = nl.recv(1 << 16)
            if not data:
                return
            off = 0
            while off + 16 <= len(data):
                ln, typ = struct.unpack_from("=IH", data, off)
                if typ == _NLMSG_DONE:
                    return
                if typ == _NLMSG_ERROR:
                    err = struct.unpack_from("=i", data, off + 16)[0]
                    if sockid is not None or err == 0:
                        return  # exact lookup: ENOENT = socket closed
                    raise OSError(-err, "sock_diag dump failed")
                m = off + 16  # struct inet_diag_msg
                fam = data[m]
                sport, dport = struct.unpack_from(">HH", data, m + 4)
                local = _addr(fam, data[m + 8:m + 24], sport)
                peer = _addr(fam, data[m + 24:m + 40], dport)
                inode = struct.unpack_from("=I", data, m + 68)[0]
                info, a = None, m + 72
                while a + 4 <= off + ln:
                    alen, atyp = struct.unpack_from("=HH", data, a)
                    if alen < 4:
                        break
                    if atyp == _INET_DIAG_INFO:
                        info = data[a + 4:a + alen]
                    a += (alen + 3) & ~3
                yield inode, local, peer, data[m + 4:m + 52], info
                off += (ln + 3) & ~3
            if sockid is not None:
                return


def _tcp_from_info(local: str, peer: str, info: bytes) -> TcpSock:
    """struct tcp_info (linux/tcp.h): u32 fields from offset 8, u64 counters from 104."""
    s = TcpSock(local=local, peer=peer)
    u32 = lambda i: struct.unpack_from("=I", info, 8 + 4 * i)[0]  # noqa: E731
    s.rtt, s.rttvar = u32(15) / 1000.0, u32(16) / 1000.0           # usec -> ms
    s.retrans_total = u32(23)
    if len(info) >= 136:
        s.tx = struct.unpack_from("=Q", info, 120)[0]               # bytes_acked
        s.rx = struct.unpack_from("=Q", info, 128)[0]               # bytes_received
    if len(info) >= 152:
        s.segs_out = struct.unpack_from("=I", info, 136)[0]
        mr = struct.unpack_from("=I", info, 148)[0]
        s.minrtt = 0.0 if mr == 0xFFFFFFFF else mr / 1000.0
    return s


def _socket_inodes(pid: int) -> set[int]:
    out = set()
    try:
        for fd in os.scandir(f"/proc/{pid}/fd"):
            try:
                link = os.readlink(fd.path)
            except OSError:
                continue
            if link.startswith("socket:["):
                out.add(int(link[8:-1]))
    except OSError:
        pass
    return out


class Sampler:
    """Snapshots of one process's sockets. Netlink first, `ss` if netlink is unavailable.

    The client's TCP sockets are found once with a dump (matched by inode against
    /proc/<pid>/fd); after that each tick is an exact lookup by address, so the cost
    does not grow with the number of sockets on the machine."""

    INODE_TTL = 3.0  # re-read /proc/<pid>/fd this often (reconnect opens new sockets)

    def __init__(self, pid: int):
        self.pid = pid
        self.netlink = True
        self._inodes: set[int] = set()
        self._inodes_t = -1e9
        self._known: list[tuple[int, bytes]] = []  # (family, sockid) of the client's TCP sockets

    def _refresh_inodes(self, now: float) -> bool:
        """True if the set of the process's sockets changed."""
        if now - self._inodes_t < self.INODE_TTL:
            return False
        self._inodes_t = now
        new = _socket_inodes(self.pid)
        changed = new != self._inodes
        self._inodes = new
        return changed

    def _discover(self, snap: Snapshot) -> None:
        self._known = []
        for fam in (socket.AF_INET, socket.AF_INET6):
            for inode, local, peer, sid, info in _diag(socket.IPPROTO_TCP, fam, 1 << _TCP_ESTABLISHED, True):
                if inode in self._inodes and info:
                    self._known.append((fam, sid))
                    snap.tcp.append(_tcp_from_info(local, peer, info))

    def snapshot(self, udp: bool = True) -> Snapshot:
        if not self.netlink:
            return snapshot(self.pid)
        snap = Snapshot(time.monotonic())
        try:
            changed = self._refresh_inodes(snap.t)
            if changed or not self._known:
                if not changed:  # nothing known yet: make sure the inode list is fresh
                    self._inodes_t = -1e9
                    self._refresh_inodes(snap.t)
                self._discover(snap)
            else:
                for fam, sid in self._known:
                    for _inode, local, peer, _sid, info in _diag(socket.IPPROTO_TCP, fam, 0xFFFFFFFF, True, sid):
                        if info:
                            snap.tcp.append(_tcp_from_info(local, peer, info))
                if len(snap.tcp) < len(self._known):  # a socket closed: rediscover next time
                    self._known = []
            if udp:
                for fam in (socket.AF_INET, socket.AF_INET6):
                    for inode, _local, peer, _sid, _info in _diag(socket.IPPROTO_UDP, fam, 0xFFFFFFFF, False):
                        if inode in self._inodes:
                            snap.udp_peers.append("*" if peer.endswith(":0") else peer)
        except OSError:
            self.netlink = False
            return snapshot(self.pid)
        return snap


def _port(addr: str) -> str:
    return addr.rsplit(":", 1)[-1] if ":" in addr else ""


def ema(prev: float | None, value: float, dt: float, tau: float) -> float:
    """Exponential moving average with time constant tau (seconds), independent of the sample rate."""
    if prev is None or tau <= 0:
        return value
    a = 1.0 - math.exp(-max(dt, 0.0) / tau)
    return prev + a * (value - prev)


def rates(prev: Snapshot | None, cur: Snapshot, server_port: int,
          udp_peers: list[str] | None = None) -> Rates:
    """Instantaneous rates between two snapshots. `udp_peers` overrides cur.udp_peers
    (UDP is sampled less often than TCP)."""
    r = Rates()
    if udp_peers is not None:
        cur = Snapshot(cur.t, cur.tcp, udp_peers)
    main = next((s for s in cur.tcp if _port(s.peer) == str(server_port)), cur.tcp[0] if cur.tcp else None)
    udp_to_server = [p for p in cur.udp_peers if _port(p) == str(server_port)]
    r.udp_sockets = len(cur.udp_peers)
    if main is None:
        r.transport = "UDP" if udp_to_server else "no connection"
        return r
    r.transport = "TCP+UDP" if udp_to_server else "TCP"
    r.rtt, r.rttvar, r.minrtt = main.rtt, main.rttvar, main.minrtt or None
    r.retrans = main.retrans_total
    r.retrans_pct = 100.0 * main.retrans_total / main.segs_out if main.segs_out else 0.0
    if prev is not None:
        old = next((s for s in prev.tcp if s.local == main.local and s.peer == main.peer), None)
        dt = cur.t - prev.t
        if old is not None and dt > 0:
            r.rx_bps = max(0, main.rx - old.rx) * 8 / dt
            r.tx_bps = max(0, main.tx - old.tx) * 8 / dt
    return r


CLK_TCK = os.sysconf("SC_CLK_TCK")


def proc_cpu_seconds(pid: int) -> float | None:
    """utime + stime of the whole process (all threads), in seconds."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            fields = f.read().rsplit(b")", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / CLK_TCK  # fields 14 and 15 of stat(5)
    except (OSError, IndexError, ValueError):
        return None


def proc_rss_mb(pid: int) -> float | None:
    try:
        with open(f"/proc/{pid}/statm", "rb") as f:
            return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 2**20
    except (OSError, IndexError, ValueError):
        return None


def session_state_path(pid: int):
    """Small JSON with log-derived diagnostics, written by the manager, read by the overlay."""
    from pathlib import Path
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/freerdp3-manager-{os.getuid()}"
    return Path(base) / "freerdp3-manager" / f"{pid}.json"


def read_session_state(pid: int) -> tuple[float, dict] | None:
    path = session_state_path(pid)
    try:
        mtime = path.stat().st_mtime
        return mtime, json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def human_bps(bps: float) -> str:
    for unit, div in (("Gbit/s", 1e9), ("Mbit/s", 1e6), ("kbit/s", 1e3)):
        if bps >= div:
            return f"{bps / div:.1f} {unit}"
    return f"{bps:.0f} bit/s"
