"""Main window: profile list, editor tabs, command preview, session log."""

from __future__ import annotations

import html
import sys

from PySide6.QtCore import QEvent, QObject, QRectF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QAction, QColor, QFont, QGuiApplication, QIcon, QKeySequence, QPainter, QPalette, QPen, QTextCharFormat
from PySide6.QtWidgets import (
    QScrollArea,
    QSizePolicy,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

import os
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, QSettings, QTimer, QUrl
from PySide6.QtGui import QDesktopServices

from . import __version__, binaries, cmdline, keystore, sdlkeys
from .profile import Profile, load_all
from .runner import LOG_DIR, Session

STATE_TEXT = {
    "idle": "not started",
    "starting": "starting…",
    "running": "connecting…",
    "connected": "connected",
    "stopping": "stopping…",
    "finished": "finished",
    "failed": "error",
}
LEVEL_COLOR = {"ERROR": "#e05561", "FATAL": "#e05561", "WARN": "#d7a542", "DEBUG": "#7f8c98", "TRACE": "#7f8c98"}


def _lines(text: str) -> list[str]:
    return [s for s in (x.strip() for x in text.splitlines()) if s]


def _mix(a: QColor, b: QColor, t: float) -> QColor:
    return QColor(round(a.red() + (b.red() - a.red()) * t), round(a.green() + (b.green() - a.green()) * t),
                  round(a.blue() + (b.blue() - a.blue()) * t))


def paint_hint_plate(lbl: QLabel) -> None:
    """Hint plate under the label text: window background tinted with the accent color, a thin
    accent border and an accent stripe on the left.

    Painted from the label's palette at paint time, so it suits Breeze light and dark and follows
    a KDE color scheme switch without any bookkeeping.
    """
    pal = lbl.palette()
    win, accent = pal.color(QPalette.ColorRole.Window), pal.color(QPalette.ColorRole.Highlight)
    r = QRectF(lbl.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
    p = QPainter(lbl)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(_mix(win, accent, 0.40), 1))
    p.setBrush(_mix(win, accent, 0.12))
    p.drawRoundedRect(r, 3, 3)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(accent)
    p.drawRoundedRect(QRectF(r.left(), r.top(), 3, r.height()), 1.5, 1.5)
    p.end()


class WrapFitter(QObject):
    """Keeps a word-wrapped QLabel exactly as tall as its text at its current width.

    Watches Resize (width changed) and Paint (text changed via setText); setFixedHeight only
    runs when the needed height differs, so it does not loop.
    """

    def eventFilter(self, obj: QObject, ev: QEvent) -> bool:
        if ev.type() == QEvent.Type.Paint and isinstance(obj, QLabel) and obj.property("hint_plate"):
            paint_hint_plate(obj)  # QLabel paints its text on top right after this
        if ev.type() in (QEvent.Type.Resize, QEvent.Type.Paint) and isinstance(obj, QLabel):
            width = obj.width()
            if width > 0:
                need = obj.heightForWidth(width)
                if need > 0 and need != obj.height():
                    obj.setFixedHeight(need)
        return False


# Window size choices for /size, grouped by aspect ratio (the group is the item tooltip).
SIZE_PRESETS: list[tuple[str, list[str]]] = [
    ("16:9", ["3840x2160", "3200x1800", "2560x1440", "2048x1152", "1920x1080", "1600x900",
              "1536x864", "1366x768", "1280x720"]),
    ("16:10", ["3840x2400", "2560x1600", "1920x1200", "1680x1050", "1440x900", "1280x800"]),
    ("21:9 ultrawide", ["5120x2160", "3440x1440", "2560x1080"]),
    ("4:3 and 5:4", ["1600x1200", "1400x1050", "1280x1024", "1024x768"]),
    ("share of this screen", [f"{p}%" for p in range(90, 45, -5)]),
]


class TileGrid(QWidget):
    """Group boxes as a mosaic: as many equal columns as fit the width, reflowed on resize,
    so a tab grows sideways instead of downwards on a wide window."""

    def __init__(self, tiles: list[QWidget], min_col: int = 340, max_cols: int = 3,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._tiles = tiles
        self._max_cols = max_cols
        self._min_col = min_col
        self._cols = 0
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(10)
        self._place(1)

    def resizeEvent(self, ev):
        cols = max(1, min(len(self._tiles), self._max_cols, (ev.size().width() + 10) // (self._min_col + 10)))
        if cols != self._cols:
            self._place(cols)
        super().resizeEvent(ev)

    def _place(self, cols: int) -> None:
        for t in self._tiles:
            self._grid.removeWidget(t)
        for i, t in enumerate(self._tiles):
            self._grid.addWidget(t, i // cols, i % cols, Qt.AlignmentFlag.AlignTop)
        for c in range(max(cols, self._cols)):
            self._grid.setColumnStretch(c, 1 if c < cols else 0)
        self._cols = cols


class ProfileEditor(QTabWidget):
    """Edits one Profile. Emits `changed` on any user edit."""

    changed = Signal()
    binary_changed = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._loading = False
        self._tab_of: dict[QWidget, QScrollArea] = {}
        self._wrap_fitter = WrapFitter(self)

        # --- Connection
        self.name = QLineEdit()
        self.host = QLineEdit()
        self.host.setPlaceholderText("srv.example.local or 10.0.0.5")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.username = QLineEdit()
        self.domain = QLineEdit()
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setPlaceholderText("empty: ask when connecting")
        self.save_password = QCheckBox("Store password in KWallet")
        if not keystore.available():
            self.save_password.setEnabled(False)
            self.save_password.setText("Store password (secret storage unavailable)")
        self.security = self._combo(cmdline.SECURITY)
        self.cert = self._combo(cmdline.CERT)
        self.auth = self._combo(cmdline.AUTH)
        self.security.setToolTip("/sec: transport security negotiation. “auto” lets client and server agree.")
        self.cert.setToolTip("/cert: what to do with a server certificate that is not trusted yet.")
        self.auth.setToolTip("/auth-pkg-list: which authentication packages NLA may use.")
        srv, f = self._tile("Server")
        f.addRow("Profile", self.name)
        f.addRow("Address", self._srow(self.host, 1, "Port", self.port))
        acc, f = self._tile("Account")
        f.addRow("User", self._srow(self.username, 1, "Domain", self.domain, 1))
        f.addRow("Password", self.password)
        f.addRow(self.save_password)
        sec, f = self._tile("Security")
        f.addRow("Mode", self.security)
        f.addRow("Certificate", self.cert)
        f.addRow("NLA", self.auth)
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(TileGrid([srv, acc, sec]))
        v.addStretch(1)
        self._add_tab(w, "Connection")

        # --- Display
        self.fullscreen = QCheckBox("Fullscreen")
        self.size = QComboBox()
        self.size.setEditable(True)
        self.size.setMaxVisibleItems(40)
        self.size.setToolTip("/size: window size in pixels (WxH), or a share of this screen "
                             "(90% = 90% of width and height).\nAny other value can be typed in; "
                             "empty: the client default (1024x768).")
        for group, sizes in SIZE_PRESETS:
            if self.size.count():
                self.size.insertSeparator(self.size.count())
            for sz in sizes:
                self.size.addItem(sz)
                self.size.setItemData(self.size.count() - 1, group, Qt.ItemDataRole.ToolTipRole)
        self.size.insertSeparator(self.size.count())
        self.size.addItem("", "")  # data "" so _set_combo("") finds this item, not a separator
        self.size.setItemData(self.size.count() - 1, "client default", Qt.ItemDataRole.ToolTipRole)
        self.workarea = QCheckBox("Whole work area")
        self.workarea.setToolTip("+workarea: the whole screen without panels; the window size is ignored.")
        self.dynamic_resolution = QCheckBox("Dynamic resolution")
        self.dynamic_resolution.setToolTip("+dynamic-resolution: the server changes its resolution "
                                           "when the window is resized, instead of scaling the picture.")
        self.multimon = QCheckBox("Multiple")
        self.multimon.setToolTip("/multimon: span the session over several monitors.")
        self.monitors = QLineEdit()
        self.monitors.setPlaceholderText("numbers, e.g. 0,1")
        self.monitors.setToolTip("/monitors: which monitors to use (fullscreen/multimon only).")
        self.monitors.setMaximumWidth(220)
        self.overlay = QCheckBox("Statistics window")
        self.overlay.setToolTip("Statistics window over RDP: RTT, throughput, transport, codecs, client CPU.")
        self.sdl_info = QCheckBox("Built-in FreeRDP overlay from the start (+sdl-info)")
        self.sdl_info.setToolTip(
            "Show sdl-freerdp3’s own overlay (3.34+) from the start of the session.\n"
            "Updated once a second: frame codecs, RDP traffic, "
            "RTT and bandwidth as measured by RDP (works for UDP too), FreeRDP/SDL versions, decoders.\n"
            "Without this box it is still available via a hotkey (see “SDL keys”).")
        self.scale = QComboBox()
        for v in (100, 140, 180):
            self.scale.addItem(f"{v}%", v)
        self.scale.setToolTip("/scale: device scale (DeviceScaleFactor), mostly affects "
                              "Microsoft Store apps. Usually 100%.")
        self.scale_desktop = QComboBox()
        self.scale_desktop.addItem("not set: client decides", 0)
        for v in cmdline.SCALE_DESKTOP_STEPS:
            self.scale_desktop.addItem(f"{v}%", v)
        self.scale_desktop.addItem("other…", -1)
        self._scale_desktop_prev = 0
        self.scale_desktop.currentIndexChanged.connect(self._scale_desktop_picked)
        self.scale_desktop.setToolTip(
            "/scale-desktop: Windows desktop scale (DesktopScaleFactor), like “Scale” in "
            "Settings → Display: 150% makes text, icons and windows 1.5 times larger.\n"
            "Sent when connecting. If a session is already open on the server, the new scale may "
            "apply only after signing out (logoff), not after a plain disconnect.\n"
            "“other…” sets any value 100–500 (e.g. 110 or 135); FreeRDP sends it as is. "
            "Windows’ own list has only the steps above, so check the result in the session "
            "under Settings → Display.")
        win, f = self._tile("Window")
        f.addRow("Size", self.size)
        f.addRow(self._hrow(self.fullscreen, self.workarea))
        f.addRow(self.dynamic_resolution)
        mon, f = self._tile("Monitors and scale")
        f.addRow("Monitors", self._hrow(self.multimon, self.monitors))
        f.addRow("Desktop scale", self.scale_desktop)
        f.addRow("Device scale", self.scale)
        ovl, f = self._tile("Overlays")
        f.addRow(self.overlay)
        f.addRow(self.sdl_info)
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(TileGrid([win, mon, ovl]))
        v.addStretch(1)
        self._add_tab(w, "Display")

        # --- Graphics and network
        self.preset = QComboBox()
        for key, (label, _) in cmdline.GFX_PRESETS.items():
            self.preset.addItem(label, key)
        self.gfx_custom = QLineEdit()
        self.gfx_custom.setPlaceholderText("e.g. AVC444,progressive")
        self.gfx_custom.setToolTip("Codec list passed as /gfx:…; used when the mode is “custom”.")
        self.network = QComboBox()
        self.network.addItems(cmdline.NETWORK_TYPES)
        self.hw_decode = QCheckBox("Hardware H.264 decoding (VA-API, /gdi:hw)")
        self.hw_decode.setToolTip(
            "H.264 and AVC444 are decoded by the GPU through FFmpeg VA-API instead of the CPU.\n"
            "Requires FreeRDP built with WITH_FFMPEG_HWACCEL=ON and a working VA-API;\n"
            "to check, vainfo must list VAProfileH264High. NVIDIA needs the\n"
            "libva-nvidia-driver package, Intel needs intel-media-driver, AMD needs mesa.\n\n"
            "If VA-API fails to start, the client falls back to the CPU: the session keeps running,\n"
            "and the status shows “decoding: CPU — VA-API failed to start”.\n"
            "A decoded frame is copied from video memory back to system memory,\n"
            "so the gain shows on video and scrolling, not on a static desktop.\n"
            "In xfreerdp3, /gdi:hw also changes how X11 drawing is done.")
        self.multitransport = QCheckBox("UDP transport (multitransport)")
        self.udp_note = QLabel()
        self.udp_note.setWordWrap(True)
        self.auto_reconnect = QCheckBox("Reconnect automatically")
        self.reconnect_retries = QSpinBox()
        self.reconnect_retries.setRange(0, 1000)
        self.reconnect_retries.setSpecialValueText("unlimited")
        self.timeout = QSpinBox()
        self.timeout.setRange(0, 600000)
        self.timeout.setSingleStep(1000)
        self.timeout.setSuffix(" ms")
        self.timeout.setSpecialValueText("default (9 s / 15 s)")
        self.timeout.setToolTip(
            "/timeout sets several FreeRDP values at once:\n"
            "• time allowed for the TCP connection to the server (default 15 s);\n"
            "• the pause between auto-reconnect attempts in sdl-freerdp3 and xfreerdp3 (default 15 s);\n"
            "• how long to wait for data acknowledgement before treating the connection as dropped "
            "(TCP_USER_TIMEOUT, default 9 s);\n"
            "• how long to wait for the server to activate the session at logon (default 9 s).\n\n"
            "The reconnect pause cannot be set separately. 5000 ms gives fast reconnects and "
            "is safe for RTT up to ~200 ms. Do not go below 3000 ms: on a slow or busy "
            "server the logon may not activate in time.\n"
            "How long the server keeps a disconnected session is set by the Windows policy "
            "“Set time limit for disconnected sessions”.")
        self.reconnect_hint = QLabel()
        self.reconnect_hint.setWordWrap(True)
        hint = QLabel(
            "<small>Without <b>/gfx</b> the client offers H.264, AVC444 and RemoteFX, and the server picks. "
            "A bare <b>/gfx</b> with no parameters <b>disables</b> all codecs. "
            "AVC444 must be allowed on the server by the policy "
            "“Prioritize H.264/AVC 444 graphics mode”.</small>"
        )
        hint.setWordWrap(True)
        pic, f = self._tile("Picture")
        f.addRow("Mode", self.preset)
        f.addRow("Custom /gfx", self.gfx_custom)
        f.addRow(hint)
        f.addRow(self.hw_decode)
        net, f = self._tile("Network")
        f.addRow("Type", self.network)
        f.addRow(self.multitransport)
        f.addRow(self.udp_note)
        rec, f = self._tile("Reconnect")
        f.addRow(self.auto_reconnect)
        f.addRow("Attempts", self.reconnect_retries)
        f.addRow("Timeout", self.timeout)
        f.addRow(self.reconnect_hint)
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(TileGrid([pic, net, rec]))
        v.addStretch(1)
        for sig in (self.timeout.valueChanged, self.reconnect_retries.valueChanged, self.auto_reconnect.toggled):
            sig.connect(self._update_reconnect_hint)
        self._add_tab(w, "Graphics and network")

        # --- Redirection
        self.clipboard = QCheckBox("Shared clipboard")
        self.audio = self._combo(cmdline.AUDIO)
        self.microphone = QCheckBox("Microphone")
        self.home_drive = QCheckBox("Home folder as a drive")
        self.drives = QPlainTextEdit()
        self.drives.setPlaceholderText("one per line:  name=/path\ne.g.  share=/mnt/share")
        self.drives.setMaximumHeight(90)
        self.audio.setToolTip("Where the session’s sound plays: /sound (this computer), "
                              "/audio-mode:server or /audio-mode:none.")
        self.microphone.setToolTip("/microphone: pass this computer’s microphone to the session.")
        self.clipboard.setToolTip("Copy and paste text, pictures and files both ways "
                                  "(on by default; unchecked adds -clipboard).")
        self.home_drive.setToolTip("+home-drive: your home folder appears in the session as a drive.")
        self.drives.setToolTip("/drive:name,path for each line: the folder appears in the session "
                               "under “This PC” as a drive called name.")
        snd, f = self._tile("Sound and clipboard")
        f.addRow("Audio", self.audio)
        f.addRow(self.microphone)
        f.addRow(self.clipboard)
        drv, f = self._tile("Drives")
        f.addRow(self.home_drive)
        f.addRow(self.drives)
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(TileGrid([snd, drv]))
        v.addStretch(1)
        self._add_tab(w, "Redirection")

        # --- Advanced
        bin_row = QHBoxLayout()
        self.binary = QComboBox()
        self.binary.setEditable(True)
        self.binary.addItems(binaries.detect() or binaries.CANDIDATES)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse_binary)
        bin_row.addWidget(self.binary, 1)
        bin_row.addWidget(browse)
        self.binary_info = QLabel()
        self.binary_info.setWordWrap(True)
        self.title = QLineEdit()
        self.title.setPlaceholderText(cmdline.DEFAULT_TITLE)
        self.title.setToolTip("Fields: " + ", ".join(f"{{{k}}}: {v}" for k, v in cmdline.TITLE_FIELDS.items()))
        title_hint = QLabel("<small>Fields: " + " ".join(f"{{{k}}}" for k in cmdline.TITLE_FIELDS)
                            + ". Set at launch; live figures are in the statistics window.</small>")
        title_hint.setWordWrap(True)
        self.log_level = QComboBox()
        self.log_level.addItems(cmdline.LOG_LEVELS)
        self.verbose = QCheckBox("Verbose")
        self.verbose.setToolTip("Adds security negotiation and network autodetect to the log.\n"
                                "UDP, GFX version and codecs are always logged.")
        self.log_level.setToolTip("/log-level: FreeRDP's general log level.")
        self.extra = QPlainTextEdit()
        self.extra.setPlaceholderText(
            "one argument per line, no quotes, passed as is\n"
            "for example:\n/kbd:remap:0x3a=0x1d\n-grab-keyboard\n# lines starting with # are ignored"
        )
        # Room for the 5-line example plus one; longer lists scroll. Capped, so the tab no longer
        # holds the window tall (the trailing stretch in _add_tab packs the rows at the top).
        doc_margin = 2 * int(self.extra.document().documentMargin())
        self.extra.setMaximumHeight(6 * self.extra.fontMetrics().lineSpacing()
                                    + doc_margin + 2 * self.extra.frameWidth() + 4)
        cli, f = self._tile("Client")
        f.addRow(bin_row)
        f.addRow(self.binary_info)
        f.addRow("Log level", self._hrow(self.log_level, self.verbose))
        ttl, f = self._tile("Window title")
        f.addRow(self.title)
        f.addRow(title_hint)
        ext, f = self._tile("Extra arguments")
        f.addRow(self.extra)
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(TileGrid([cli, ttl, ext], max_cols=2))
        v.addStretch(1)
        self._add_tab(w, "Advanced")

        # --- All options (from /help of the selected binary)
        w = QWidget()
        v = QVBoxLayout(w)
        self.opt_filter = QLineEdit()
        self.opt_filter.setPlaceholderText("search options… (double-click adds to extra arguments)")
        # One line per option: switch | its arguments | description. Long cells are elided;
        # the full syntax and description are in the row tooltip.
        self.opt_table = QTableWidget(0, 3)
        self.opt_table.setHorizontalHeaderLabels(["Option", "Arguments", "Description"])
        hh = self.opt_table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hh.setStretchLastSection(True)
        self.opt_table.setColumnWidth(0, 180)
        self.opt_table.setColumnWidth(1, 260)
        vh = self.opt_table.verticalHeader()
        vh.hide()
        vh.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        vh.setMinimumSectionSize(0)  # Breeze's minimum would keep rows ~30 px tall
        vh.setDefaultSectionSize(self.opt_table.fontMetrics().height() + 6)
        self.opt_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.opt_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.opt_table.setWordWrap(False)
        self.opt_table.setAlternatingRowColors(True)
        self.opt_table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.opt_filter.textChanged.connect(self._filter_options)
        self.opt_table.cellDoubleClicked.connect(self._option_to_extra)
        v.addWidget(self.opt_filter)
        v.addWidget(self.opt_table)
        self._add_tab(w, "All options")

        for widget in self.findChildren(QWidget):
            if widget is self.opt_filter:
                continue
            if isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(self._emit_changed)
                if widget.isEditable():
                    widget.editTextChanged.connect(self._emit_changed)
            elif isinstance(widget, QCheckBox):
                widget.toggled.connect(self._emit_changed)
            elif isinstance(widget, QSpinBox):
                widget.valueChanged.connect(self._emit_changed)
            elif isinstance(widget, QPlainTextEdit):
                widget.textChanged.connect(self._emit_changed)
            elif isinstance(widget, QLineEdit) and widget.parent() is not None \
                    and not isinstance(widget.parent(), (QComboBox, QSpinBox)):
                widget.textChanged.connect(self._emit_changed)
        self.binary.editTextChanged.connect(lambda t: self.binary_changed.emit(t))
        self.preset.currentIndexChanged.connect(self._sync_enabled)
        self.fullscreen.toggled.connect(self._sync_enabled)
        self.workarea.toggled.connect(self._sync_enabled)
        self.auto_reconnect.toggled.connect(self._sync_enabled)

    # -- helpers ---------------------------------------------------------
    def _add_tab(self, w: QWidget, title: str) -> None:
        """Tabs scroll instead of imposing their full height/width on the window."""
        # Breeze forms grow only Expanding fields; a word-wrapped QLabel (Preferred) would stay at
        # its narrow sizeHint and wrap into a tall column. Let hints use the full field width.
        # The form also reserves height from that narrow hint, so pin each label's height to what
        # its text needs at the width it actually got.
        for lbl in w.findChildren(QLabel):
            if lbl.wordWrap():
                lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                lbl.installEventFilter(self._wrap_fitter)
                if lbl is not getattr(self, "binary_info", None):
                    self._style_hint(lbl)
        # With no field able to take spare height, the form spreads its rows over the whole tab
        # (Redirection: a few checkboxes far apart). A trailing stretch keeps them packed at the top.
        form = w.layout()
        if isinstance(form, QFormLayout) and not any(
            (item := form.itemAt(row, QFormLayout.ItemRole.FieldRole)) is not None
            and (fw := item.widget()) is not None
            and fw.sizePolicy().verticalPolicy() in (QSizePolicy.Policy.Expanding, QSizePolicy.Policy.MinimumExpanding)
            and fw.maximumHeight() >= 10000
            for row in range(form.rowCount())
        ):
            filler = QWidget()
            filler.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
            form.addRow(filler)
        area = QScrollArea()
        area.setWidget(w)
        area.setWidgetResizable(True)
        area.setFrameShape(QScrollArea.Shape.NoFrame)
        self.addTab(area, title)
        self._tab_of[w] = area

    @staticmethod
    def _hrow(*widgets: QWidget) -> QHBoxLayout:
        """Several related controls on one form row, packed to the left."""
        row = QHBoxLayout()
        row.setSpacing(12)
        for wdg in widgets:
            row.addWidget(wdg)
        row.addStretch(1)
        return row

    def show_tab_of(self, widget: QWidget) -> None:
        """Switch to the tab that contains widget (it may sit inside a tile)."""
        w = widget
        while w is not None and w not in self._tab_of:
            w = w.parentWidget()
        if w is not None:
            self.setCurrentIndex(self.indexOf(self._tab_of[w]))

    @staticmethod
    def _tile(title: str) -> tuple[QGroupBox, QFormLayout]:
        """A titled group box with its own form, one tile of a TileGrid."""
        box = QGroupBox(title)
        return box, QFormLayout(box)

    @staticmethod
    def _srow(*items) -> QHBoxLayout:
        """Form row of fields that share the width: an int after a widget is its stretch,
        a str becomes a caption label."""
        row = QHBoxLayout()
        row.setSpacing(8)
        for it in items:
            if isinstance(it, int):
                row.setStretch(row.count() - 1, it)
            elif isinstance(it, str):
                row.addSpacing(6)
                row.addWidget(QLabel(it))
            else:
                row.addWidget(it)
        return row

    @staticmethod
    def _style_hint(lbl: QLabel) -> None:
        lbl.setProperty("hint_plate", True)
        lbl.setContentsMargins(11, 5, 8, 5)  # room for the stripe and some padding

    @staticmethod
    def _combo(mapping: dict[str, str]) -> QComboBox:
        cb = QComboBox()
        for key, label in mapping.items():
            cb.addItem(label, key)
        return cb

    def _select_scale_desktop(self, value: int) -> None:
        """Select a desktop scale, adding a non-standard value (110, 135…) in sorted order."""
        cb = self.scale_desktop
        with QSignalBlocker(cb):
            if cb.findData(value) < 0:
                pos = next((i for i in range(1, cb.count())
                            if cb.itemData(i) == -1 or cb.itemData(i) > value), cb.count())
                cb.insertItem(pos, f"{value}%", value)
            cb.setCurrentIndex(max(0, cb.findData(value)))
        self._scale_desktop_prev = cb.currentIndex()

    def _scale_desktop_picked(self, index: int) -> None:
        cb = self.scale_desktop
        if cb.itemData(index) != -1:
            self._scale_desktop_prev = index
            return
        cur = cb.itemData(self._scale_desktop_prev) or 100
        value, ok = QInputDialog.getInt(self, "Desktop scale", "Scale, % (100–500):",
                                        max(100, cur), 100, 500, 5)
        if ok:
            self._select_scale_desktop(value)
        else:
            with QSignalBlocker(cb):
                cb.setCurrentIndex(self._scale_desktop_prev)
        self._emit_changed()

    @staticmethod
    def _set_combo(cb: QComboBox, value) -> None:
        i = cb.findData(value)
        if i < 0:
            i = cb.findText(str(value))
        if i >= 0:
            cb.setCurrentIndex(i)
        elif cb.isEditable():
            cb.setEditText(str(value))

    def _emit_changed(self, *_):
        if not self._loading:
            self.changed.emit()

    def _sync_enabled(self, *_):
        self.gfx_custom.setEnabled(self.preset.currentData() == "custom")
        self.size.setEnabled(not self.fullscreen.isChecked() and not self.workarea.isChecked())
        self.workarea.setEnabled(not self.fullscreen.isChecked())
        self.reconnect_retries.setEnabled(self.auto_reconnect.isChecked())
        self._update_reconnect_hint()

    def _update_reconnect_hint(self, *_):
        self.reconnect_hint.setText("<small>" + cmdline.reconnect_summary(
            self.timeout.value(), self.auto_reconnect.isChecked(), self.reconnect_retries.value()) + "</small>")

    def _browse_binary(self):
        path, _ = QFileDialog.getOpenFileName(self, "FreeRDP client", "/usr/bin")
        if path:
            self.binary.setEditText(path)

    # -- binary / options --------------------------------------------------
    def show_binary(self, info: binaries.BinaryInfo) -> None:
        sdl = "sdl" in os.path.basename(info.path or info.requested)
        if sdl:
            sc = sdlkeys.shortcuts()
            if sc["SDL_Fullscreen"]:
                toggle = sc["SDL_Fullscreen"]
                tip = (f"Toggle fullscreen: {sc['SDL_Fullscreen']}\nMinimize: {sc['SDL_Minimize']}\n"
                       f"Grab keyboard and mouse: {sc['SDL_Grab']}\nDisconnect: {sc['SDL_Disconnect']}")
            else:
                toggle, tip = "", "SDL hotkeys are disabled (see “SDL keys”)."
        else:
            toggle, tip = "Ctrl+Alt+Enter", "Toggle fullscreen: Ctrl+Alt+Enter"
        self.fullscreen.setText(f"Fullscreen ({toggle})" if toggle else "Fullscreen")
        self.fullscreen.setToolTip(tip)
        has_info = info.has("sdl-info")
        self.sdl_info.setEnabled(has_info)
        if has_info:
            sc = sdlkeys.shortcuts()
            hk = f", {sc['SDL_Info']}" if sc["SDL_Info"] else ""
            self.sdl_info.setText(f"Built-in FreeRDP overlay (+sdl-info{hk})")
        else:
            self.sdl_info.setText("Built-in FreeRDP overlay (sdl-freerdp3 3.34+ only)")
        color = "#e05561" if info.error else "palette(text)"
        self.binary_info.setText(f"<span style='color:{color}'>{info.summary}</span><br><small>{info.path or ''}</small>")
        hw = info.build_flag("WITH_FFMPEG_HWACCEL")
        if hw == "OFF":
            self.hw_decode.setText("Hardware H.264 decoding: client built without WITH_FFMPEG_HWACCEL")
        else:
            self.hw_decode.setText("Hardware H.264 decoding (VA-API, /gdi:hw)")
        # HEVC mode needs a client built with WITH_GFX_AZURE (experimental in FreeRDP 3.34+)
        hevc_ok = info.build_flag("WITH_GFX_AZURE") == "ON"
        item = self.preset.model().item(self.preset.findData("hevc"))
        item.setEnabled(hevc_ok or self.preset.currentData() == "hevc")  # never hide the current choice
        item.setToolTip(
            "H.265 with 4:4:4 color, AVC444 for servers without HEVC (/gfx:AVC444,HEVC).\n"
            "Windows sends HEVC only from servers with a GPU (Azure Virtual Desktop, Windows 365);\n"
            "other servers stay on AVC444. Experimental in FreeRDP."
            if hevc_ok else
            "The selected client is built without WITH_GFX_AZURE: no HEVC support.")
        udp = info.build_flag("WITH_RDPEUDP")
        if info.error:
            self.udp_note.setText("")
        elif udp == "ON":
            self.udp_note.setText("<small>The binary is built with RDP-UDP. UDP 3389 must be open on the server.</small>")
        else:
            self.udp_note.setText(
                f"<small><span style='color:#d7a542'>The binary is built with WITH_RDPEUDP={udp}</span>: "
                "TCP only. Rebuild the PKGBUILD with RDP-UDP (3.34).</small>"
            )
        self._options = info.options
        self.opt_table.setRowCount(len(info.options))
        mono = QFont("monospace")
        for row, o in enumerate(info.options):
            tip = f"<p style='white-space:pre-wrap'><code>{html.escape(o.syntax)}</code></p>" \
                  f"<p>{html.escape(o.description)}</p>"
            cells = (QTableWidgetItem(o.flag), QTableWidgetItem(o.args), QTableWidgetItem(o.description))
            cells[0].setData(Qt.ItemDataRole.UserRole, o)
            for col, it in enumerate(cells):
                if col < 2:
                    it.setFont(mono)
                it.setToolTip(tip)
                self.opt_table.setItem(row, col, it)
        self._filter_options(self.opt_filter.text())

    def _filter_options(self, text: str) -> None:
        t = text.casefold().strip()
        for row in range(self.opt_table.rowCount()):
            hit = not t or any(t in self.opt_table.item(row, c).text().casefold() for c in range(3))
            self.opt_table.setRowHidden(row, not hit)

    def _option_to_extra(self, row: int, _col: int) -> None:
        o: binaries.HelpOption = self.opt_table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        stub = {"enable": f"+{o.name}", "disable": f"-{o.name}", "toggle": f"/{o.name}"}.get(o.kind, f"/{o.name}:")
        text = self.extra.toPlainText().rstrip("\n")
        self.extra.setPlainText((text + "\n" if text else "") + stub)
        self.show_tab_of(self.extra)
        self.extra.setFocus()
        cur = self.extra.textCursor()
        cur.movePosition(cur.MoveOperation.End)
        self.extra.setTextCursor(cur)

    # -- profile <-> widgets ---------------------------------------------
    def load(self, p: Profile, password: str | None) -> None:
        self._loading = True
        blockers = [QSignalBlocker(w) for w in (self.binary,)]
        try:
            c, d, g, t, r, a = p.connection, p.display, p.graphics, p.transport, p.redirect, p.advanced
            self.name.setText(p.name)
            self.host.setText(c.host)
            self.port.setValue(c.port or 3389)
            self.username.setText(c.username)
            self.domain.setText(c.domain)
            self.password.setText(password or "")
            self.save_password.setChecked(c.save_password)
            self._set_combo(self.security, c.security)
            self._set_combo(self.cert, c.cert)
            self._set_combo(self.auth, c.auth)
            self.fullscreen.setChecked(d.fullscreen)
            self._set_combo(self.size, d.size)
            self.dynamic_resolution.setChecked(d.dynamic_resolution)
            self.workarea.setChecked(d.workarea)
            self.multimon.setChecked(d.multimon)
            self.monitors.setText(d.monitors)
            self._set_combo(self.scale, d.scale)
            self.sdl_info.setChecked(d.sdl_info)
            self._select_scale_desktop(d.scale_desktop)
            self._set_combo(self.preset, g.preset)
            self.gfx_custom.setText(g.gfx_custom)
            self._set_combo(self.network, g.network)
            self.hw_decode.setChecked(g.hw_decode)
            self.multitransport.setChecked(t.multitransport)
            self.auto_reconnect.setChecked(t.auto_reconnect)
            self.reconnect_retries.setValue(t.reconnect_retries)
            self.timeout.setValue(t.timeout_ms)
            self.clipboard.setChecked(r.clipboard)
            self._set_combo(self.audio, r.audio)
            self.microphone.setChecked(r.microphone)
            self.home_drive.setChecked(r.home_drive)
            self.drives.setPlainText("\n".join(r.drives))
            self._set_combo(self.binary, a.binary)
            self.title.setText(a.title)
            self.overlay.setChecked(a.overlay)
            self._set_combo(self.log_level, a.log_level)
            self.verbose.setChecked(a.verbose_transport_log)
            self.extra.setPlainText("\n".join(a.extra_args))
        finally:
            del blockers
            self._loading = False
        self._sync_enabled()

    def apply_to(self, p: Profile) -> None:
        c, d, g, t, r, a = p.connection, p.display, p.graphics, p.transport, p.redirect, p.advanced
        p.name = self.name.text().strip() or "Unnamed"
        c.host = self.host.text().strip()
        c.port = self.port.value()
        c.username = self.username.text().strip()
        c.domain = self.domain.text().strip()
        c.save_password = self.save_password.isChecked()
        c.security = self.security.currentData()
        c.cert = self.cert.currentData()
        c.auth = self.auth.currentData()
        d.fullscreen = self.fullscreen.isChecked()
        d.size = self.size.currentText().strip()
        d.dynamic_resolution = self.dynamic_resolution.isChecked()
        d.workarea = self.workarea.isChecked()
        d.multimon = self.multimon.isChecked()
        d.monitors = self.monitors.text().strip()
        d.scale = self.scale.currentData()
        d.sdl_info = self.sdl_info.isChecked()
        d.scale_desktop = max(0, self.scale_desktop.currentData() or 0)
        g.preset = self.preset.currentData()
        g.gfx_custom = self.gfx_custom.text().strip()
        g.network = self.network.currentText()
        g.hw_decode = self.hw_decode.isChecked()
        t.multitransport = self.multitransport.isChecked()
        t.auto_reconnect = self.auto_reconnect.isChecked()
        t.reconnect_retries = self.reconnect_retries.value()
        t.timeout_ms = self.timeout.value()
        r.clipboard = self.clipboard.isChecked()
        r.audio = self.audio.currentData()
        r.microphone = self.microphone.isChecked()
        r.home_drive = self.home_drive.isChecked()
        r.drives = _lines(self.drives.toPlainText())
        a.binary = self.binary.currentText().strip() or "sdl-freerdp3"
        a.title = self.title.text().strip()
        a.overlay = self.overlay.isChecked()
        a.log_level = self.log_level.currentText()
        a.verbose_transport_log = self.verbose.isChecked()
        a.extra_args = _lines(self.extra.toPlainText())

    def typed_password(self) -> str:
        return self.password.text()


class ImportDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Import command line")
        v = QVBoxLayout(self)
        v.addWidget(QLabel("Paste an xfreerdp3 / sdl-freerdp3 command:"))
        self.text = QPlainTextEdit()
        self.text.setPlaceholderText("sdl-freerdp3 /v:srv /u:DOMAIN\\user /size:1920x1080 /gfx:AVC444 +clipboard")
        v.addWidget(self.text)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self.resize(640, 200)


class SdlKeysDialog(QDialog):
    """Modifier of sdl-freerdp3 hotkeys (~/.config/freerdp/sdl-freerdp.json, for all profiles)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("sdl-freerdp3 hotkeys")
        self._data = sdlkeys.load()
        v = QVBoxLayout(self)
        v.setSizeConstraint(QVBoxLayout.SizeConstraint.SetMinimumSize)
        f = QFormLayout()
        self.mod = QComboBox()
        for label, mask in sdlkeys.MODIFIERS.items():
            self.mod.addItem(label, mask)
        cur = sdlkeys.current_mask(self._data)
        label = sdlkeys.modifier_label(cur)
        if label is None:  # hand-written in the file: keep it selectable
            self.mod.addItem("From file: " + " + ".join(cur), cur)
            self.mod.setCurrentIndex(self.mod.count() - 1)
        else:
            self.mod.setCurrentIndex(self.mod.findText(label))
        f.addRow("Modifier", self.mod)
        v.addLayout(f)
        self.table = QLabel()
        self.table.setTextFormat(Qt.TextFormat.RichText)
        v.addWidget(self.table)
        note = QLabel(
            "<small>Applies to all profiles and to sdl-freerdp3 started by hand; "
            "takes effect for new connections.<br>"
            "A pressed combination does not reach Windows: with right Shift, type the capital letters from the table "
            "with left Shift. With Ctrl+Alt, KDE may intercept combinations until "
            "keyboard grab is on.<br>"
            f"File: {sdlkeys.config_path()}</small>")
        note.setWordWrap(True)
        v.addWidget(note)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self.mod.currentIndexChanged.connect(self._render)
        self._render()
        self.setMinimumWidth(560)

    def mask(self) -> list[str]:
        return list(self.mod.currentData())

    def _render(self, *_):
        data = dict(self._data, SDL_KeyModMask=self.mask())
        sc = sdlkeys.shortcuts(data)
        rows = "".join(
            f"<tr><td>{action}</td><td>&nbsp;&nbsp;<b>{sc[k] or '—'}</b></td></tr>"
            for k, (action, _d) in sdlkeys.ACTIONS.items())
        self.table.setText(f"<table>{rows}</table>")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"FreeRDP3 Manager {__version__}")
        self.setWindowIcon(app_icon())
        self.profiles: list[Profile] = []
        self.current: Profile | None = None
        self.dirty = False
        self.sessions: dict[str, Session] = {}
        self.logs: dict[str, list[tuple[str, str]]] = {}
        self.overlays: dict[str, QProcess] = {}

        # left: profiles
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._select_row)
        self.list.itemDoubleClicked.connect(lambda _: self.connect_current())

        # right: editor + preview
        self.editor = ProfileEditor()
        self.editor.changed.connect(self._on_edit)
        self.editor.binary_changed.connect(self._on_binary)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFont(QFont("monospace"))
        self.preview.setMaximumHeight(110)
        self.preview.setMinimumHeight(50)
        self.warnings = QLabel()
        self.warnings.setWordWrap(True)
        self.warnings.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        # log
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.RichText)
        self.status.setWordWrap(True)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(QFont("monospace", 9))
        self.log.setMaximumBlockCount(20000)
        self.log_filter = QLineEdit()
        self.log_filter.setPlaceholderText("filter log…")
        self.log_filter.textChanged.connect(self._render_log)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.addWidget(self.editor, 1)
        rv.addWidget(QLabel("Command (password hidden; passed to the process via /args-from:stdin):"))
        rv.addWidget(self.preview)
        rv.addWidget(self.warnings)

        logw = QWidget()
        lv = QVBoxLayout(logw)
        lv.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        top.addWidget(self.status, 1)
        top.addWidget(self.log_filter)
        b_copy = QPushButton(QIcon.fromTheme("edit-copy"), "")
        b_copy.setToolTip("Copy the current session log")
        b_copy.clicked.connect(self.copy_log)
        b_dir = QPushButton(QIcon.fromTheme("folder-open"), "Logs")
        b_dir.setToolTip(f"Open the session log folder ({LOG_DIR})")
        b_dir.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(LOG_DIR))))
        top.addWidget(b_copy)
        top.addWidget(b_dir)
        lv.addLayout(top)
        lv.addWidget(self.log)

        self.vsplit = vsplit = QSplitter(Qt.Orientation.Vertical)
        vsplit.addWidget(right)
        vsplit.addWidget(logw)
        vsplit.setChildrenCollapsible(False)
        vsplit.setSizes([560, 220])
        self.hsplit = hsplit = QSplitter()
        hsplit.addWidget(self.list)
        hsplit.addWidget(vsplit)
        hsplit.setChildrenCollapsible(False)
        hsplit.setStretchFactor(1, 1)
        hsplit.setSizes([240, 940])
        self.list.setMinimumWidth(120)
        self.full_view = hsplit
        self.compact_view = self._build_compact()
        self.compact = False
        self.setCentralWidget(hsplit)

        self._build_toolbar()
        # Development aid: warn when the source on disk is newer than the running code.
        self._src_dir = Path(__file__).resolve().parent
        self._src_mtime = self._source_mtime()
        self._code_timer = QTimer(self)
        self._code_timer.timeout.connect(self._check_code_update)
        self._code_timer.start(5000)
        self.reload()
        self.resize(1180, 820)
        self._ui = QSettings("freerdp3-manager", "main")
        for split, key in ((self.hsplit, "hsplit"), (self.vsplit, "vsplit")):
            if (st := self._ui.value(key)) is not None:
                split.restoreState(st)
        if str(self._ui.value("compact", "false")).lower() in ("true", "1"):
            self.set_compact(True, save_geometry=False)
        elif (g := self._ui.value("geometry")) is not None:
            self.restoreGeometry(g)

    # -- compact view ------------------------------------------------------
    def _build_compact(self) -> QWidget:
        """Profile + login + password + connect: for users who need nothing else.
        The fields mirror the full editor, so both views always show the same profile state."""
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(8)
        f = QFormLayout()
        f.setVerticalSpacing(6)
        self.c_profile = QComboBox()
        self.c_profile.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.c_profile.currentIndexChanged.connect(self._compact_profile)
        self.c_user = QLineEdit()
        self.c_user.setPlaceholderText("DOMAIN\\user or user")
        self.c_user.textEdited.connect(self._compact_user)
        self.c_password = QLineEdit()
        self.c_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.c_password.setPlaceholderText("empty: ask when connecting")
        self.c_password.textEdited.connect(lambda t: self.editor.password.setText(t))
        self.c_password.returnPressed.connect(self.connect_current)
        self.c_user.returnPressed.connect(self.connect_current)
        self.c_save = QCheckBox("Remember")
        self.c_save.setToolTip("Store the password in KWallet" if self.editor.save_password.isEnabled()
                               else "Secret storage is unavailable")
        self.c_save.setEnabled(self.editor.save_password.isEnabled())
        self.c_save.toggled.connect(lambda on: self.editor.save_password.setChecked(on))
        f.addRow("Profile", self.c_profile)
        f.addRow("Login", self.c_user)
        pw_row = QHBoxLayout()
        pw_row.setSpacing(8)
        pw_row.addWidget(self.c_password, 1)
        pw_row.addWidget(self.c_save)
        f.addRow("Password", pw_row)
        v.addLayout(f)
        self.c_status = QLabel()
        self.c_status.setWordWrap(True)
        self.c_status.setTextFormat(Qt.TextFormat.RichText)
        self.c_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.c_status.hide()
        v.addWidget(self.c_status)
        row = QHBoxLayout()
        self.c_connect = QPushButton(QIcon.fromTheme("media-playback-start"), "Connect")
        self.c_connect.setDefault(True)
        self.c_connect.clicked.connect(self._compact_connect)
        icon = QIcon.fromTheme("view-fullscreen")
        full = QPushButton(icon, "" if not icon.isNull() else "Full view")  # text only without an icon theme
        full.setToolTip("Full view: all settings, command and log (Ctrl+Shift+M)")
        full.clicked.connect(lambda: self.set_compact(False))
        row.addWidget(self.c_connect, 1)
        row.addWidget(full)
        v.addLayout(row)
        w.installEventFilter(self)  # width change re-wraps the status line -> refit height
        return w

    def eventFilter(self, obj, ev):
        if obj is getattr(self, "compact_view", None) and ev.type() == QEvent.Type.Resize:
            self._fit_compact_height()
        return super().eventFilter(obj, ev)

    def _fit_compact_height(self) -> None:
        """Compact view: the window is exactly as tall as its content, so no empty gaps can
        appear between fields and buttons; only the width stays resizable."""
        if not self.compact:
            return
        lay = self.compact_view.layout()
        lay.activate()
        width = self.compact_view.width()
        need = lay.totalHeightForWidth(width) if lay.hasHeightForWidth() else lay.totalSizeHint().height()
        # toolbar and status bar are hidden in compact mode and there is no menu bar,
        # so the central widget is the whole client area
        if need > 0 and (self.minimumHeight() != need or self.maximumHeight() != need):
            self.setFixedHeight(need)

    def _unfix_height(self) -> None:
        self.setMinimumHeight(0)
        self.setMaximumHeight(16777215)  # QWIDGETSIZE_MAX

    def set_compact(self, on: bool, save_geometry: bool = True) -> None:
        if on == self.compact:
            return
        if save_geometry:
            self._ui.setValue("geometry_compact" if self.compact else "geometry", self.saveGeometry())
        if not on:
            self._unfix_height()
        self.takeCentralWidget()  # keep both views alive; setCentralWidget would delete the old one
        self.compact = on
        self.setCentralWidget(self.compact_view if on else self.full_view)
        self.toolbar.setVisible(not on)
        self.statusBar().setVisible(not on)
        self._sync_compact()
        g = self._ui.value("geometry_compact" if on else "geometry")
        if g is not None:
            self.restoreGeometry(g)
        elif on:
            self.setMinimumSize(0, 0)
            self.resize(380, self.compact_view.sizeHint().height())
        else:  # never been in full view on this machine: do not keep the compact window's size
            self.resize(max(self.width(), 1100), max(self.height(), 750))
        if not on and self.height() < 500:
            # 0.2.10 could save the compact window's fixed height as the full view's geometry
            self.resize(self.width(), 750)
        if on:
            self._fit_compact_height()
        self._ui.setValue("compact", on)
        self.a_compact.setChecked(on)
        if on:
            (self.c_password if self.c_user.text() else self.c_user).setFocus()

    def _sync_compact(self) -> None:
        """Editor -> compact fields (after a profile is loaded or the view switched)."""
        with QSignalBlocker(self.c_profile), QSignalBlocker(self.c_user), \
                QSignalBlocker(self.c_password), QSignalBlocker(self.c_save):
            self.c_profile.clear()
            for p in self.profiles:
                self.c_profile.addItem(p.name, p.id)
            self.c_profile.setCurrentIndex(max(0, self.list.currentRow()))
            user, dom = self.editor.username.text(), self.editor.domain.text()
            self.c_user.setText(f"{dom}\\{user}" if dom and user else user)
            self.c_password.setText(self.editor.password.text())
            self.c_save.setChecked(self.editor.save_password.isChecked())
        self._update_compact_status()

    def _compact_profile(self, row: int) -> None:
        self.list.setCurrentRow(row)
        if self.list.currentRow() != row:  # switch cancelled in the unsaved-changes dialog
            with QSignalBlocker(self.c_profile):
                self.c_profile.setCurrentIndex(self.list.currentRow())

    def _compact_user(self, text: str) -> None:
        dom, sep, user = text.partition("\\")
        if sep:
            self.editor.domain.setText(dom.strip())
            self.editor.username.setText(user.strip())
        else:
            self.editor.domain.setText("")
            self.editor.username.setText(text.strip())

    def _compact_connect(self) -> None:
        s = self.sessions.get(self.current.id) if self.current else None
        if s is not None and s.running:
            s.stop()
        else:
            self.connect_current()

    def _update_compact_status(self) -> None:
        if not hasattr(self, "c_status"):
            return
        s = self.sessions.get(self.current.id) if self.current else None
        live = s is not None and s.running
        self.c_connect.setText("Disconnect" if live else "Connect")
        self.c_connect.setIcon(QIcon.fromTheme("media-playback-stop" if live else "media-playback-start"))
        if s is None:
            self.c_status.setText("")
            self.c_status.hide()
            self._fit_compact_height()
            return
        color = {"connected": "#3fb950", "failed": "#e05561"}.get(s.state, "palette(text)")
        parts = [f"<span style='color:{color}'>● {STATE_TEXT.get(s.state, s.state)}</span>"]
        if s.last_error:
            parts.append(f"<span style='color:#e05561'>{s.last_error}</span>")
        if s.state == "finished" and s.exit_code is not None:
            parts.append(s.exit_meaning or f"code {s.exit_code}")
        self.c_status.setText(" · ".join(parts))
        self.c_status.show()
        self._fit_compact_height()

    # -- toolbar -----------------------------------------------------------
    def _build_toolbar(self):
        tb = QToolBar("Main")
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        tb.setMovable(False)
        self.addToolBar(tb)
        self.toolbar = tb

        def act(text, icon, slot, shortcut=None):
            a = QAction(QIcon.fromTheme(icon), text, self)
            a.triggered.connect(slot)
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
            tb.addAction(a)
            return a

        act("New", "list-add", self.new_profile, "Ctrl+N")
        act("Clone", "edit-copy", self.clone_profile)
        act("Delete", "list-remove", self.delete_profile)
        act("Import…", "document-import", self.import_command)
        tb.addSeparator()
        self.a_save = act("Save", "document-save", self.save_current, "Ctrl+S")
        self.a_connect = act("Connect", "media-playback-start", self.connect_current, "Ctrl+Return")
        self.a_reconnect = act("Reconnect with new settings", "view-refresh", self.reconnect_current, "Ctrl+R")
        self.a_stop = act("Disconnect", "media-playback-stop", self.stop_current)
        tb.addSeparator()
        act("Copy command", "edit-copy-path", self.copy_command)
        act("Statistics window", "view-statistics", self.show_overlay_current)
        act("SDL keys…", "input-keyboard", self.edit_sdl_keys)
        tb.addSeparator()
        self.a_compact = act("Compact view", "view-restore", lambda: self.set_compact(not self.compact),
                             "Ctrl+Shift+M")
        self.a_compact.setCheckable(True)
        self.a_compact.setToolTip("Profile, login and password only (Ctrl+Shift+M to go back)")
        self.addAction(self.a_compact)  # shortcut keeps working while the toolbar is hidden

    # -- profiles ----------------------------------------------------------
    def reload(self, select_id: str | None = None):
        self.profiles, errors = load_all()
        if errors:
            QMessageBox.warning(self, "Profiles", "Could not read:\n" + "\n".join(errors))
        if not self.profiles:
            p = Profile(name="Windows Server 2022")
            p.save()
            self.profiles = [p]
        self._fill_list(select_id or (self.current.id if self.current else None))

    def _fill_list(self, select_id: str | None):
        with QSignalBlocker(self.list):
            self.list.clear()
            row = 0
            for i, p in enumerate(self.profiles):
                it = QListWidgetItem(p.name)
                it.setData(Qt.ItemDataRole.UserRole, p.id)
                self.list.addItem(it)
                if p.id == select_id:
                    row = i
        self._refresh_list_marks()
        self.list.setCurrentRow(row)
        self._select_row(row)

    def _refresh_list_marks(self):
        for i in range(self.list.count()):
            it = self.list.item(i)
            s = self.sessions.get(it.data(Qt.ItemDataRole.UserRole))
            live = s is not None and s.running
            it.setIcon(QIcon.fromTheme("network-connect") if live else QIcon())
            f = it.font()
            f.setBold(live)
            it.setFont(f)

    def _select_row(self, row: int):
        if row < 0 or row >= len(self.profiles):
            return
        new = self.profiles[row]
        if self.current is not None and self.current is not new and self.dirty:
            if not self._confirm_discard():
                with QSignalBlocker(self.list):
                    self.list.setCurrentRow(self.profiles.index(self.current))
                return
        same = self.current is not None and self.current.id == new.id
        typed = self.editor.typed_password() if same else ""
        self.current = new
        pw = typed or (keystore.get(new.id) if new.connection.save_password else None)
        self.editor.load(new, pw)
        self.dirty = False
        self._sync_compact()
        self._on_binary(new.advanced.binary)
        self._render_log()
        self._update_status()

    def _confirm_discard(self) -> bool:
        r = QMessageBox.question(
            self, "Unsaved changes", f"Save changes to “{self.current.name}”?",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
        )
        if r == QMessageBox.StandardButton.Save:
            self.save_current()
            return True
        return r == QMessageBox.StandardButton.Discard

    def new_profile(self):
        p = Profile()
        p.save()
        self.dirty = False
        self.reload(p.id)

    def clone_profile(self):
        if not self.current:
            return
        self._commit()
        p = self.current.clone()
        p.save()
        self.dirty = False
        self.reload(p.id)

    def delete_profile(self):
        if not self.current:
            return
        if QMessageBox.question(self, "Delete", f"Delete profile “{self.current.name}”?") != QMessageBox.StandardButton.Yes:
            return
        keystore.delete(self.current.id)
        self.current.delete()
        self.current = None
        self.dirty = False
        self.reload()

    def import_command(self):
        dlg = ImportDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.text.toPlainText().strip():
            return
        try:
            p, pw, notes = cmdline.import_command(dlg.text.toPlainText().replace("\\\n", " "), Profile(name="Imported"))
        except ValueError as e:
            QMessageBox.warning(self, "Import", f"Could not parse the command: {e}")
            return
        if p.connection.host:
            p.name = p.connection.host
        if pw:
            if keystore.available() and QMessageBox.question(
                self, "Import", "The command contains a password. Save it in KWallet (it will not go into the profile file)?"
            ) == QMessageBox.StandardButton.Yes:
                p.connection.save_password = keystore.set(p.id, pw)
        p.save()
        self.dirty = False
        self.reload(p.id)
        if notes:
            QMessageBox.information(self, "Import", "\n".join(notes))

    def _commit(self) -> None:
        """Copy editor state into the current profile object (no disk write)."""
        if self.current:
            self.editor.apply_to(self.current)

    def save_current(self):
        if not self.current:
            return
        self._commit()
        p = self.current
        pw = self.editor.typed_password()
        if p.connection.save_password and pw:
            if not keystore.set(p.id, pw):
                QMessageBox.warning(self, "Password", "Could not save the password in the secret storage.")
                p.connection.save_password = False
        elif not p.connection.save_password:
            keystore.delete(p.id)
        p.save()
        self.dirty = False
        self.reload(p.id)

    # -- editor events -----------------------------------------------------
    def _on_edit(self):
        self.dirty = True
        self._update_preview()

    def _on_binary(self, text: str):
        info = binaries.inspect(text or "sdl-freerdp3")
        self.editor.show_binary(info)
        self._update_preview()

    def _current_info(self) -> binaries.BinaryInfo:
        return binaries.inspect(self.editor.binary.currentText() or "sdl-freerdp3")

    def _update_preview(self):
        if not self.current:
            return
        tmp = Profile.from_dict(self.current.to_dict())
        self.editor.apply_to(tmp)
        info = self._current_info()
        has_pw = bool(self.editor.typed_password())
        args, warns = cmdline.build(tmp, info, cmdline.PASSWORD_MASK if has_pw else None)
        self.preview.setPlainText(cmdline.preview(info.path or tmp.advanced.binary, args))
        if self.dirty:
            warns = ["there are unsaved changes", *warns]
        self.warnings.setText("<br>".join(f"<span style='color:#d7a542'>⚠ {w}</span>" for w in warns))

    def copy_log(self):
        if not self.current:
            return
        text = "\n".join(t for t, _ in self.logs.get(self.current.id, []))
        QGuiApplication.clipboard().setText(text)
        s = self.sessions.get(self.current.id)
        where = f", file: {s.log_path}" if s and s.log_path else ""
        self.statusBar().showMessage(f"Log copied{where}", 6000)

    def copy_command(self):
        QGuiApplication.clipboard().setText(self.preview.toPlainText())
        self.statusBar().showMessage("Command copied (password masked)", 3000)

    # -- sessions ----------------------------------------------------------
    def _session(self, pid: str) -> Session:
        s = self.sessions.get(pid)
        if s is None:
            s = Session(pid, self)
            s.line.connect(lambda text, lvl, pid=pid: self._log_line(pid, text, lvl))
            s.state_changed.connect(lambda _st, pid=pid: self._session_state(pid))
            s.diagnostics_changed.connect(lambda pid=pid: pid == (self.current and self.current.id) and self._update_status())
            self.sessions[pid] = s
        return s

    def _launch(self, restart: bool):
        if not self.current:
            return
        self._commit()
        p = self.current
        info = self._current_info()
        if not info.path:
            QMessageBox.critical(self, "Client", info.error)
            return
        if not p.connection.host:
            QMessageBox.warning(self, "Connection", "No server specified.")
            return
        pw = self.editor.typed_password() or None
        if pw is None:
            pw, ok = QInputDialog.getText(
                self, "Password", f"Password for {p.connection.username or 'user'}@{p.connection.host}:",
                QLineEdit.EchoMode.Password,
            )
            if not ok:
                return
            pw = pw or None
        args, warns = cmdline.build(p, info, pw)
        if "No server specified" in warns:
            return
        if self.dirty:
            self.save_current()
        s = self._session(p.id)
        if s.running and not restart:
            if QMessageBox.question(self, "Session", "The profile is already connected. Reconnect with the current settings?") != QMessageBox.StandardButton.Yes:
                return
        self.logs[p.id] = []
        self._render_log()
        masked, _ = cmdline.build(p, info, cmdline.PASSWORD_MASK if pw else None)
        s.start(info.path, args, p.name, cmdline.preview(info.path, masked))

    def connect_current(self):
        self._launch(restart=False)

    def reconnect_current(self):
        self._launch(restart=True)

    def stop_current(self):
        if self.current and (s := self.sessions.get(self.current.id)):
            s.stop()

    def _session_state(self, pid: str):
        s = self.sessions.get(pid)
        prof = next((p for p in self.profiles if p.id == pid), None)
        if s and s.state == "running" and prof and prof.advanced.overlay:
            self._start_overlay(pid)
        elif s and s.state == "finished":
            self._stop_overlay(pid)
        self._refresh_list_marks()
        if self.current and pid == self.current.id:
            self._update_status()

    def _start_overlay(self, pid: str):
        s = self.sessions.get(pid)
        if not s or not s.running:
            return
        old = self.overlays.get(pid)
        if old is not None and old.state() != QProcess.ProcessState.NotRunning:
            return
        prof = next((p for p in self.profiles if p.id == pid), None)
        proc = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        root = str(Path(__file__).resolve().parent.parent)
        env.insert("PYTHONPATH", root + (":" + env.value("PYTHONPATH") if env.value("PYTHONPATH") else ""))
        if os.environ.get("DISPLAY"):
            env.insert("QT_QPA_PLATFORM", "xcb")  # XWayland: KWin honours stay-on-top there
        proc.setProcessEnvironment(env)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.ForwardedChannels)
        proc.start(sys.executable, [
            "-m", "freerdp3_manager.overlay",
            "--pid", str(s.proc.processId()),
            "--port", str(prof.connection.port if prof else 3389),
            "--name", prof.name if prof else "RDP",
        ])
        self.overlays[pid] = proc

    def _stop_overlay(self, pid: str):
        proc = self.overlays.pop(pid, None)
        if proc is not None and proc.state() != QProcess.ProcessState.NotRunning:
            proc.terminate()

    def show_overlay_current(self):
        if not self.current:
            return
        s = self.sessions.get(self.current.id)
        if not s or not s.running:
            self.statusBar().showMessage("No active session for this profile", 3000)
            return
        self._start_overlay(self.current.id)

    def _log_line(self, pid: str, text: str, level: str):
        self.logs.setdefault(pid, []).append((text, level))
        if self.current and pid == self.current.id:
            flt = self.log_filter.text().casefold()
            if not flt or flt in text.casefold():
                self._append_log(text, level)

    def _append_log(self, text: str, level: str):
        fmt = QTextCharFormat()
        if level in LEVEL_COLOR:
            fmt.setForeground(QColor(LEVEL_COLOR[level]))
        cur = self.log.textCursor()
        cur.movePosition(cur.MoveOperation.End)
        if not self.log.document().isEmpty():
            cur.insertBlock()
        cur.insertText(text, fmt)
        self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def _render_log(self, *_):
        self.log.clear()
        if not self.current:
            return
        flt = self.log_filter.text().casefold()
        for text, level in self.logs.get(self.current.id, []):
            if not flt or flt in text.casefold():
                self._append_log(text, level)

    def _update_status(self):
        self._update_compact_status()
        if not self.current:
            return
        s = self.sessions.get(self.current.id)
        if s is None:
            self.status.setText("<b>Session:</b> not started")
            return
        parts = [f"<b>Session:</b> {STATE_TEXT.get(s.state, s.state)}"]
        if s.log_path:
            self.status.setToolTip(f"Log: {s.log_path}")
        if s.last_error:
            parts.append(f"<span style='color:#e05561'>{s.last_error}</span>")
        if s.exit_code is not None and s.state == "finished":
            if s.exit_meaning:
                parts.append(s.exit_meaning)
            parts.append(f"code {s.exit_code}")
        if s.udp_state:
            color = "#d7a542" if s.udp_state.startswith("rejected") else "palette(text)"
            parts.append(f"<b>UDP:</b> <span style='color:{color}'>{s.udp_state}</span>")
        if s.decode_state:
            color = "#d7a542" if s.decode_state.startswith("CPU —") else "palette(text)"
            parts.append(f"<b>decoding:</b> <span style='color:{color}'>{s.decode_state}</span>")
        if s.krb_fallback:
            parts.append("<span style='color:#d7a542'>Kerberos not configured → NTLM "
                         "(choose “NTLM only” on the “Connection” tab)</span>")
        if s.resolution:
            parts.append(f"<b>screen:</b> {s.resolution}")
        if s.gfx_version or s.gfx_total:
            share = s.gfx_share()
            parts.append(f"<b>GFX {s.gfx_version}:</b> {share or 'no data'}"
                         + ("" if not share or any(k.startswith("AVC") for k in s.gfx_total)
                            else " <span style='color:#d7a542'>(H.264 not used)</span>"))
        if s.error_count:
            parts.append(f"<span style='color:#e05561'><b>errors:</b> {s.error_count}</span>")
        self.status.setText(" · ".join(parts))

    def _source_mtime(self) -> float:
        return max((f.stat().st_mtime for f in self._src_dir.glob("*.py")), default=0.0)

    def _check_code_update(self):
        if self._source_mtime() > self._src_mtime:
            self._code_timer.stop()
            lbl = QLabel("<b style='color:#d7a542'>⚠ The manager code was updated: restart it "
                         "for the changes to take effect</b>")
            self.statusBar().addPermanentWidget(lbl)
            self.setWindowTitle(self.windowTitle() + " (restart required)")

    def edit_sdl_keys(self):
        dlg = SdlKeysDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            try:
                path = sdlkeys.save_mask(dlg.mask())
            except OSError as e:
                QMessageBox.warning(self, "SDL keys", f"Could not write the file: {e}")
                return
            self._on_binary(self.editor.binary.currentText())
            self.statusBar().showMessage(f"Saved to {path}. Applies to new connections.", 8000)

    # -- close -------------------------------------------------------------
    def closeEvent(self, ev):
        if self.dirty and self.current and not self._confirm_discard():
            ev.ignore()
            return
        live = [s for s in self.sessions.values() if s.running]
        if live:
            r = QMessageBox.question(
                self, "Active sessions",
                f"Running sessions: {len(live)}. Closing the manager disconnects them "
                "(the server-side session is kept). Close?",
            )
            if r != QMessageBox.StandardButton.Yes:
                ev.ignore()
                return
            for s in live:
                s.proc.terminate()
                s.proc.waitForFinished(3000)
        for pid in list(self.overlays):
            self._stop_overlay(pid)
        self._ui.setValue("geometry_compact" if self.compact else "geometry", self.saveGeometry())
        self._ui.setValue("compact", self.compact)
        self._ui.setValue("hsplit", self.hsplit.saveState())
        self._ui.setValue("vsplit", self.vsplit.saveState())
        ev.accept()


ICON_DIR = Path(__file__).resolve().parent / "icons"


def app_icon() -> QIcon:
    icon = QIcon()
    for f in sorted(ICON_DIR.glob("freerdp3-manager-*.png")):
        icon.addFile(str(f))
    return icon if not icon.isNull() else QIcon.fromTheme("krdc")


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("freerdp3-manager")
    app.setDesktopFileName("freerdp3-manager")
    app.setWindowIcon(app_icon())
    if os.geteuid() == 0:
        r = QMessageBox.warning(
            None, "Running as root",
            "FreeRDP3 Manager is running as root (for example from a console after su/sudo).\n\n"
            "• profiles and settings come from /root/.config, not from your home folder;\n"
            "• the user’s KWallet is unavailable, KDE styling and icons are not applied;\n"
            "• the RDP client gets root rights: clipboard and drives are redirected as root.\n\n"
            "Start the manager as your own user. Continue anyway?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if r != QMessageBox.StandardButton.Yes:
            return 1
    w = MainWindow()
    w.show()
    return app.exec()
