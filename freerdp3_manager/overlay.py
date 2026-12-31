"""Small always-on-top statistics window for one running client.

Runs as a separate process (started by the manager) under XWayland
(QT_QPA_PLATFORM=xcb): there KWin honours "stay on top", which a native
Wayland client cannot request. Exits by itself when the client process ends.

    python3 -m freerdp3_manager.overlay --pid 1234 --port 3389 --name Win-IOT
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections import deque

from PySide6.QtCore import QPoint, QRectF, QSettings, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QMenu, QWidget

from . import stats

HISTORY = 90  # seconds of RTT sparkline
WIDTH = 270
INTERVALS = {250: "Smooth: 4 times a second", 1000: "Economical: once a second"}
DEFAULT_INTERVAL = 250
RATE_TAU = 1.0   # s, smoothing of ↓/↑ (RDP sends frames in bursts)
AXIS_TAU = 3.0   # s, how fast the graph's scale shrinks back after a spike
UDP_EVERY = 1.0  # s, UDP sockets change rarely; TCP is sampled every tick
CPU_TAU = 1.0    # s, smoothing of the client's CPU load
CPU_PEAK = 60    # s, window for the CPU peak value

CODEC_SHORT = {"ClearCodec": "Clear", "Progressive": "Prog", "Uncompressed": "Raw",
               "AVC444": "444", "AVC444v2": "444v2", "AVC420": "420", "Planar": "Planar",
               "HEVC420": "H265", "HEVC444": "H265 444"}
CODEC_COLOR = {"ClearCodec": "#5b9bd5", "Progressive": "#a77bd8", "Uncompressed": "#e05561",
               "AVC444": "#5fbf6f", "AVC444v2": "#5fbf6f", "AVC420": "#4fb3a9", "Planar": "#d7a542",
               "HEVC420": "#e3884a", "HEVC444": "#e3884a"}


def shares(counts: dict) -> list[tuple[str, float]]:
    total = sum(counts.values())
    if not total:
        return []
    return sorted(((k, v / total) for k, v in counts.items()), key=lambda kv: -kv[1])


def shares_text(items: list[tuple[str, float]], n: int = 3) -> str:
    return "  ".join(f"{CODEC_SHORT.get(k, k)} {v * 100:.0f}%" for k, v in items[:n])


def rtt_color(ms: float | None) -> QColor:
    if ms is None:
        return QColor("#7f8c98")
    if ms < 60:
        return QColor("#5fbf6f")
    if ms < 120:
        return QColor("#d7a542")
    return QColor("#e05561")


def cpu_color(pct: float) -> QColor | None:
    """% of one core: a full core busy decoding is where hardware decoding starts to pay off."""
    if pct >= 100:
        return QColor("#e05561")
    if pct >= 50:
        return QColor("#d7a542")
    return None


class Overlay(QWidget):
    def __init__(self, pid: int, port: int, name: str):
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        if QApplication.platformName() == "xcb":
            # override-redirect: stays above the (even fullscreen) RDP window, never takes focus
            flags |= Qt.WindowType.X11BypassWindowManagerHint
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.pid, self.port, self.name = pid, port, name
        self.started = time.monotonic()
        self.sampler = stats.Sampler(pid)
        self.prev: stats.Snapshot | None = None
        self.cur = stats.Rates()
        self.rx_avg: float | None = None
        self.tx_avg: float | None = None
        self.udp_peers: list[str] = []
        self._udp_t = -1e9
        self.rtt_hist: deque[tuple[float, float]] = deque()  # (monotonic time, rtt ms)
        self.axis: tuple[float, float] | None = None  # smoothed (lo, hi) of the graph
        self._cpu_prev: tuple[float, float] | None = None  # (monotonic, cpu seconds)
        self.cpu: float | None = None  # % of one core, smoothed
        self.cpu_hist: deque[tuple[float, float]] = deque()
        self.rss: float | None = None
        self.diag: dict = {}
        self._diag_mtime = 0.0
        self.settings = QSettings("freerdp3-manager", "overlay")
        self.compact = self.settings.value("compact", False, type=bool)
        self.opacity = float(self.settings.value("opacity", 0.85))
        self._drag: QPoint | None = None
        self.font_main = QFont("monospace", 9)
        self.font_title = QFont(self.font_main)
        self.font_title.setBold(True)
        self._resize()
        pos = self.settings.value("pos")
        if isinstance(pos, QPoint):
            self.move(pos)
        else:
            geo = QApplication.primaryScreen().availableGeometry()
            self.move(geo.right() - self.width() - 24, geo.top() + 48)
        self.interval = int(self.settings.value("interval_ms", DEFAULT_INTERVAL))
        if self.interval not in INTERVALS:
            self.interval = DEFAULT_INTERVAL
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.tick)
        self.timer.start(self.interval)
        self.tick()

    # -- data ----------------------------------------------------------------
    def tick(self):
        if not os.path.exists(f"/proc/{self.pid}"):
            QApplication.quit()
            return
        now = time.monotonic()
        want_udp = now - self._udp_t >= UDP_EVERY
        snap = self.sampler.snapshot(udp=want_udp)
        if want_udp:
            self._udp_t, self.udp_peers = now, snap.udp_peers
        dt = snap.t - self.prev.t if self.prev else 0.0
        r = stats.rates(self.prev, snap, self.port, self.udp_peers)
        self.prev = snap
        if dt > 0:
            self.rx_avg = stats.ema(self.rx_avg, r.rx_bps, dt, RATE_TAU)
            self.tx_avg = stats.ema(self.tx_avg, r.tx_bps, dt, RATE_TAU)
            r.rx_bps, r.tx_bps = self.rx_avg, self.tx_avg
        self.cur = r
        if r.rtt is not None:
            self.rtt_hist.append((now, r.rtt))
        while self.rtt_hist and now - self.rtt_hist[0][0] > HISTORY + 2:
            self.rtt_hist.popleft()
        self._update_axis(dt)
        self._sample_cpu(now)
        st = stats.read_session_state(self.pid)
        if st is not None and st[0] != self._diag_mtime:
            self._diag_mtime, self.diag = st
        self.update()

    def _update_axis(self, dt: float):
        """Graph scale: grows at once for a spike, shrinks back smoothly (no jumping line)."""
        if len(self.rtt_hist) < 2:
            return
        vals = [v for _, v in self.rtt_hist]
        lo_t, hi_t = min(vals) * 0.9, max(max(vals), 1.0) * 1.1
        if self.axis is None:
            self.axis = (lo_t, hi_t)
            return
        lo, hi = self.axis
        lo = lo_t if lo_t < lo else stats.ema(lo, lo_t, dt, AXIS_TAU)
        hi = hi_t if hi_t > hi else stats.ema(hi, hi_t, dt, AXIS_TAU)
        self.axis = (lo, hi)

    def _sample_cpu(self, now: float):
        """CPU time of the client (decode, render, network; all threads) as % of one core."""
        sec = stats.proc_cpu_seconds(self.pid)
        if sec is None:
            return
        if self._cpu_prev is not None and now > self._cpu_prev[0]:
            dt = now - self._cpu_prev[0]
            pct = max(0.0, sec - self._cpu_prev[1]) / dt * 100.0
            self.cpu = stats.ema(self.cpu, pct, dt, CPU_TAU)
            self.cpu_hist.append((now, self.cpu))
            while self.cpu_hist and now - self.cpu_hist[0][0] > CPU_PEAK:
                self.cpu_hist.popleft()
        self._cpu_prev = (now, sec)
        if int(now) != int(now - self.interval / 1000):  # RSS once a second is plenty
            self.rss = stats.proc_rss_mb(self.pid)

    def _set_interval(self, ms: int):
        self.interval = ms
        self.settings.setValue("interval_ms", ms)
        self.timer.start(ms)

    # -- drawing -------------------------------------------------------------
    def _resize(self):
        self.setFixedSize(WIDTH, 26 if self.compact else 198)

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg = QColor(24, 26, 30)
        bg.setAlphaF(self.opacity)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 7, 7)
        p.fillPath(path, bg)
        p.setPen(QPen(QColor(255, 255, 255, 40)))
        p.drawPath(path)

        c = self.cur
        col = rtt_color(c.rtt)
        el = int(time.monotonic() - self.started)
        uptime = f"{el // 3600:02d}:{el % 3600 // 60:02d}:{el % 60:02d}"
        rtt = f"{c.rtt:.0f}±{c.rttvar:.0f} ms" if c.rtt is not None else "— ms"

        p.setBrush(col)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(9, 9, 8, 8))
        p.setPen(QColor("#e6e6e6"))
        p.setFont(self.font_title)
        if self.compact:
            top = shares(self.diag.get("gfx_total") or {})
            codec = f"  {CODEC_SHORT.get(top[0][0], top[0][0])}" if top else ""
            p.drawText(QRectF(24, 0, WIDTH - 30, 26), Qt.AlignmentFlag.AlignVCenter,
                       f"{c.transport}  {rtt}  ↓{stats.human_bps(c.rx_bps)}{codec}")
            return
        p.drawText(QRectF(24, 4, 130, 18), Qt.AlignmentFlag.AlignVCenter, self.name[:18])
        p.setFont(self.font_main)
        p.setPen(QColor("#9aa4ad"))
        p.drawText(QRectF(WIDTH - 82, 4, 72, 18), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, uptime)

        p.setPen(QColor("#e6e6e6"))
        y = 24
        mn = f"  min {c.minrtt:.1f}" if c.minrtt else ""
        d = self.diag
        udp = d.get("udp_state", "")
        transport = c.transport + (" · UDP off" if udp.startswith("rejected") else "")
        lines = [
            (f"RTT  {rtt}{mn}", col),
            (f"↓ {stats.human_bps(c.rx_bps):>12}   ↑ {stats.human_bps(c.tx_bps)}", None),
            (f"{transport}  retr. {c.retrans} ({c.retrans_pct:.1f}%)",
             QColor("#d7a542") if udp.startswith("rejected") else None),
        ]
        if self.cpu is not None:
            peak = max(v for _, v in self.cpu_hist) if self.cpu_hist else self.cpu
            mem = f"  {self.rss:.0f} MB" if self.rss else ""
            lines.append((f"client CPU {self.cpu:3.0f}%  peak {peak:.0f}%{mem}", cpu_color(self.cpu)))
        gfx_head = "GFX " + (d.get("gfx_version") or "—")
        if d.get("resolution"):
            gfx_head += f"   {d['resolution']}"
        if d.get("decode_hw") is not None:
            gfx_head += "   GPU" if d["decode_hw"] else "   CPU"
        lines.append((gfx_head, QColor("#9aa4ad")))
        total = shares(d.get("gfx_total") or {})
        recent = shares(d.get("gfx_recent") or {})
        if total:
            lines.append(("total  " + shares_text(total), None))
            lines.append(((f"{d.get('window_sec', 5)} s   " + shares_text(recent)) if recent
                          else f"{d.get('window_sec', 5)} s   screen unchanged", QColor("#9aa4ad")))
        else:
            lines.append(("codecs: waiting for first GFX frames", QColor("#7f8c98")))
        for text, color in lines:
            p.setPen(color or QColor("#e6e6e6"))
            p.drawText(QRectF(10, y, WIDTH - 20, 16), Qt.AlignmentFlag.AlignVCenter, text)
            y += 16
        # stacked bar of codec shares over the whole session
        if total:
            x, bw = 10.0, WIDTH - 20.0
            p.setPen(Qt.PenStyle.NoPen)
            for k, v in total:
                p.setBrush(QColor(CODEC_COLOR.get(k, "#7f8c98")))
                p.drawRect(QRectF(x, y + 2, bw * v, 4))
                x += bw * v
            y += 6

        # RTT sparkline
        box = QRectF(10, y + 4, self.width() - 20, self.height() - y - 10)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 25)))
        p.drawRect(box)
        if len(self.rtt_hist) >= 2 and self.axis:
            lo, hi = self.axis
            span = max(hi - lo, 1.0)
            now = self.rtt_hist[-1][0]
            px_per_s = box.width() / HISTORY
            line = QPainterPath()
            first = True
            for t, v in self.rtt_hist:
                x = box.right() - (now - t) * px_per_s
                if x < box.left():
                    continue
                pt = (x, box.bottom() - 2 - (box.height() - 4) * (v - lo) / span)
                if first:
                    line.moveTo(*pt)
                    first = False
                else:
                    line.lineTo(*pt)
            p.setPen(QPen(col, 1.4))
            p.drawPath(line)
            p.setPen(QColor("#7f8c98"))
            p.setFont(QFont("monospace", 7))
            p.drawText(box.adjusted(3, 1, -3, 0), Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft, f"{hi:.0f}")
            p.drawText(box.adjusted(3, 0, -3, -1), Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft, f"{lo:.0f}")

    # -- interaction ---------------------------------------------------------
    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self._drag = ev.globalPosition().toPoint() - self.pos()
        elif ev.button() == Qt.MouseButton.RightButton:
            self._menu(ev.globalPosition().toPoint())

    def mouseMoveEvent(self, ev):
        if self._drag is not None:
            self.move(ev.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, _ev):
        if self._drag is not None:
            self._drag = None
            self.settings.setValue("pos", self.pos())

    def mouseDoubleClickEvent(self, _ev):
        self._toggle_compact()

    def _toggle_compact(self):
        self.compact = not self.compact
        self.settings.setValue("compact", self.compact)
        self._resize()
        self.update()

    def _menu(self, at: QPoint):
        m = QMenu(self)
        a = QAction("Compact view (double-click)", m, checkable=True, checked=self.compact)
        a.triggered.connect(self._toggle_compact)
        m.addAction(a)
        fr = m.addMenu("Refresh rate")
        for ms, label in INTERVALS.items():
            act = fr.addAction(label)
            act.setCheckable(True)
            act.setChecked(ms == self.interval)
            act.triggered.connect(lambda _=False, ms=ms: self._set_interval(ms))
        op = m.addMenu("Background opacity")
        for v in (1.0, 0.85, 0.7, 0.5):
            act = op.addAction(f"{int(v * 100)}%")
            act.triggered.connect(lambda _=False, v=v: self._set_opacity(v))
        m.addSeparator()
        m.addAction("Close statistics window", QApplication.quit)
        m.exec(at)

    def _set_opacity(self, v: float):
        self.opacity = v
        self.settings.setValue("opacity", v)
        self.update()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pid", type=int, required=True)
    ap.add_argument("--port", type=int, default=3389)
    ap.add_argument("--name", default="RDP")
    a = ap.parse_args()
    app = QApplication(sys.argv[:1])
    app.setApplicationName("freerdp3-manager-overlay")
    app.setQuitOnLastWindowClosed(True)
    w = Overlay(a.pid, a.port, a.name)
    w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
