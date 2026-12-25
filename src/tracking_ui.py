"""Event-track tool for the Kymograph tab: mark tracks by clicking, show them on the kymograph,
list them, edit their settings and plot position / intensity / profile / MSD of the selected one.

The computations are in tracking.py; this file is only the user interface.
"""

import copy
import time
from pathlib import Path

import matplotlib.colors as mcolors
import matplotlib.patheffects as pe
import numpy as np
from scipy.ndimage import uniform_filter1d
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle
from matplotlib.text import Text
from PyQt5 import QtCore, QtGui, QtWidgets

import kymo_io
import tracking as tr
from background import Worker
from widgets import info_button, with_info

# Track colours: vivid, mutually distinct candidates. For every image shown, the ones that
# contrast best with the colours actually on screen are used (see TrackTool.update_palette), and
# all lines/labels get a black outline so they stay visible on any colormap.
CANDIDATES = ["#00e5ff", "#ffee00", "#ff2bd6", "#00ff6a", "#ffffff", "#3d8bff", "#ff8c00",
              "#b388ff", "#c6ff00", "#ff1744"]
N_COLORS = 6
PICK_PX = 10          # a click within this many screen points of a track selects it
PART_COLOR = {"Red": "#d62728", "Green": "#1a8f3c"}     # two-colour events in the analysis plots
DRAG_PX = 6           # the mouse must move this many screen points with the button down to pan
# (matplotlib gives mouse positions in device pixels: 2 per point on a Retina screen, so both
# distances are multiplied by the canvas's device pixel ratio where they are used)
OUTLINE = [pe.Stroke(linewidth=3.2, foreground="black", alpha=0.85), pe.Normal()]


def _lab(rgb):
    """sRGB (…, 3) in 0…1 → CIE L*a*b* (D65)."""
    c = np.asarray(rgb, float)
    c = np.where(c > 0.04045, ((c + 0.055) / 1.055) ** 2.4, c / 12.92)
    xyz = c @ np.array([[0.4124, 0.2126, 0.0193], [0.3576, 0.7152, 0.1192], [0.1805, 0.0722, 0.9505]])
    xyz /= [0.9505, 1.0, 1.089]
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], -1)


def contrast_palette(pixels, n=N_COLORS):
    """The n candidates that stand out most from the displayed pixels (N × 3 RGB, 0…1).

    Score of a candidate = 10th percentile of its colour difference ΔE to the pixels, taken both over
    all pixels and over the brightest quarter (where the events are); the lower of the two counts."""
    if pixels is None or len(pixels) == 0:
        return CANDIDATES[:n]
    lab = _lab(pixels)
    bright = lab[lab[:, 0] >= np.percentile(lab[:, 0], 75)]
    scores = []
    for c in CANDIDATES:
        cl = _lab(mcolors.to_rgb(c))
        d_all = np.linalg.norm(lab - cl, axis=1)
        d_br = np.linalg.norm(bright - cl, axis=1)
        scores.append(min(np.percentile(d_all, 10), np.percentile(d_br, 10)))
    best = sorted(np.argsort(scores)[::-1][:n])       # keep the candidates' order: neighbours differ
    return [CANDIDATES[i] for i in best]


def on_white(col):
    """Darker version of a track colour for the analysis plots (white background)."""
    r, g, b = mcolors.to_rgb(col)
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    f = 0.55 if lum > 0.6 else 0.8 if lum > 0.4 else 1.0
    return (r * f, g * f, b * f)


class TrackLabel(Text):
    """The number of a track. It places itself every time it is drawn: beside the first (or, at_end,
    last) visible point of the track; where there is no room beside it, above the line at the edge of
    the plot. So it stays visible for tracks at the edge of the kymograph and in every zoom."""

    def __init__(self, t, y, text, at_end=False, **kw):
        super().__init__(t[0], y[0], text, ha="center", va="center", clip_on=True, **kw)
        self.track_t, self.track_y, self.at_end = np.asarray(t), np.asarray(y), at_end
        self.set_in_layout(False)

    def draw(self, renderer):
        ax = self.axes
        (x0, x1), (y0, y1) = sorted(ax.get_xlim()), sorted(ax.get_ylim())
        t, y = self.track_t, self.track_y
        seen = np.flatnonzero((t >= x0) & (t <= x1) & (y >= y0) & (y <= y1))
        if not len(seen):
            return
        i = seen[-1 if self.at_end else 0]
        px, py = ax.transData.transform((t[i], y[i]))
        pad = renderer.points_to_pixels(0.2 * self.get_fontsize() + 1)
        ext = self.get_window_extent(renderer)
        w, h, box = ext.width / 2 + pad, ext.height / 2 + pad, ax.bbox      # half the size of the label
        cx, cy = px + (w if self.at_end else -w), py
        if not box.x0 + w <= cx <= box.x1 - w:
            cx = min(max(cx, box.x0 + w), box.x1 - w)
            up = 1 if py + 3 * h <= box.y1 else -1       # above the line; below it at the top edge
            cy = py + up * 2 * h
        cy = min(max(cy, box.y0 + h), box.y1 - h)
        self.set_position(ax.transData.inverted().transform((cx, cy)))
        super().draw(renderer)


class TrackTool(QtCore.QObject):
    """Owns the tracks of the kymograph shown in a KymoPanel.

    panel.kymo_ax() must return the kymograph axes, panel.kymo the Kymo, panel.canvas the canvas."""
    done_changed = QtCore.pyqtSignal(str)       # .h5 path whose "done" mark changed (file browser updates)

    def __init__(self, panel):
        super().__init__(panel)
        self.p = panel
        self.path = None
        self.kymo = None
        self.tracks = []
        self.selected = None
        self.drawing = None          # clicks of the track being marked
        self.bg_region = None        # [first line, last line, first px, last px] of the marked background
        self.done = False            # event tracking of this kymograph marked as done
        self._region_drag = None     # (t, x) where the drag of a new background region started
        self._region_rect = None
        self.replace = None          # track whose path is being redrawn
        self.defaults = tr.TrackParams()
        self._artists = []
        self._rubber = None
        self._loading = False
        self.enabled = False         # tracks are drawn only while the track column is shown
        self.palette = CANDIDATES[:N_COLORS]
        self._pan = None             # mouse press on the kymograph: click or start of a drag
        self._history_timer = QtCore.QTimer(self, singleShot=True, interval=400)
        self._history_timer.timeout.connect(lambda: self.p.canvas.nav_toolbar.push_current())
        # Slow work runs in two threads, so the window never waits for it:
        #   analyser: refinement, range, intensity and MSD of tracks (tr.analyse)
        #   writer:   .tracks.json (right after every change), .tracks.csv (when the tracks are
        #             analysed, ~1.5 s after the last change) and .kymo.csv
        self.analyser = Worker(self)
        self.analyser.done.connect(self.analysed)
        self.writer = Worker(self)
        self.writer.done.connect(self.written)
        self._csv_due = False           # the CSV on disk is behind the tracks
        self._done_changed = set()      # paths whose "done" mark must be shown once it is saved
        self._message, self._kymo_message = "", ""
        self._refresh_timer = QtCore.QTimer(self, singleShot=True, interval=40)
        self._refresh_timer.timeout.connect(self.refresh)
        self._plot_timer = QtCore.QTimer(self, singleShot=True)
        self._plot_timer.timeout.connect(self.plot_when_idle)
        self._last_input = 0.0          # time of the last mouse / key action on the kymograph
        # the kymograph CSV (photon counts + display settings): written when the kymograph has
        # tracks and the display settings differ from the saved ones
        self._kymo_timer = QtCore.QTimer(self, singleShot=True, interval=2000)
        self._kymo_timer.timeout.connect(self.sync_kymo_csv)
        self._kymo_saved = {}           # path -> header last written / read
        self._n_kymos = 1
        self._marks, self._marks_bg = [], None      # clicked points + rubber band, drawn over a saved picture
        self._table_rows = []
        QtWidgets.QApplication.instance().aboutToQuit.connect(self.flush)

        self.build_panel()
        self.build_analysis()
        c = panel.canvas
        c.setFocusPolicy(QtCore.Qt.ClickFocus)
        c.mpl_connect("button_press_event", self.on_press)
        c.mpl_connect("button_release_event", self.on_release)
        c.mpl_connect("motion_notify_event", self.on_motion)
        c.mpl_connect("key_press_event", self.on_key)
        c.mpl_connect("scroll_event", self.on_scroll)
        c.mpl_connect("draw_event", self.on_draw)
        c.installEventFilter(self)     # trackpad / wheel zoom and pinch (see eventFilter)

    # ================================================================== widgets
    def build_panel(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)

        self.mark_btn = QtWidgets.QPushButton("✎  Mark new track  (T)")
        self.mark_btn.setCheckable(True)
        self.mark_btn.setStyleSheet("QPushButton:checked { background: #1d5fb0; color: white; font-weight: bold }")
        self.mark_btn.toggled.connect(self.set_marking)
        v.addWidget(with_info(self.mark_btn, "tracks"))
        self.pair_btn = QtWidgets.QPushButton("✎  Mark red + green event  (E)")
        self.pair_btn.setCheckable(True)
        self.pair_btn.setToolTip("Click along an event once: red and green are measured separately over the same time")
        self.pair_btn.setStyleSheet(self.mark_btn.styleSheet())
        self.pair_btn.toggled.connect(self.set_pair_marking)
        v.addWidget(with_info(self.pair_btn, "track_pair"))
        self.hint = QtWidgets.QLabel()
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color: #555")
        v.addWidget(self.hint)
        self.show_lines = QtWidgets.QCheckBox("Show tracks on the kymograph")
        self.show_lines.setToolTip("Untick to see the kymograph without the track lines, numbers and "
                                   "background region (the tracks are kept)")
        self.show_lines.setChecked(QtCore.QSettings().value("show_track_lines", True, type=bool))
        self.show_lines.toggled.connect(self.lines_toggled)
        v.addWidget(self.show_lines)
        self.done_box = QtWidgets.QCheckBox("✔ Done event tracking")
        self.done_box.setToolTip("Mark this kymograph as finished: it gets a ✔ in the file list "
                                 "(saved with the tracks; nothing else changes)")
        self.done_box.setStyleSheet("QCheckBox:checked { color: #1a7f37; font-weight: bold }")
        self.done_box.toggled.connect(self.done_toggled)
        v.addWidget(self.done_box)

        self.table = QtWidgets.QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["#", "Type", "Start s", "Dur s", "I", "D µm²/s"])
        for i, tip in enumerate(["Event number (colour on the plot); R / G = red / green part of one event", "Type label", "Start time (s)",
                                 "Duration (s); ◂/▸ = touches the start/end of the kymograph",
                                 "Mean intensity: photons per line, background subtracted",
                                 "Diffusion coefficient from the MSD fit (µm²/s)"]):
            self.table.horizontalHeaderItem(i).setToolTip(tip)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setMinimumHeight(140)
        self.table.itemSelectionChanged.connect(self.table_selected)
        v.addWidget(self.table, 1)

        row = QtWidgets.QHBoxLayout()
        self.redo_btn = QtWidgets.QPushButton("Redraw path")
        self.redo_btn.setToolTip("Click a new path for the selected track (its settings are kept)")
        self.redo_btn.clicked.connect(self.redraw_selected)
        self.del_btn = QtWidgets.QPushButton("Delete")
        self.del_btn.setToolTip("Delete the selected track, or both colours of a red + green event "
                                "(Delete key on the plot)")
        self.del_btn.clicked.connect(self.delete_selected)
        exp = QtWidgets.QPushButton("Show CSV")
        exp.setToolTip("Show the automatically saved <file>.tracks.csv in Finder")
        exp.clicked.connect(self.reveal_csv)
        for b in (self.redo_btn, self.del_btn, exp):
            row.addWidget(b)
        row.addWidget(info_button("track_export"))
        v.addLayout(row)

        row = QtWidgets.QHBoxLayout()
        self.link_btn = QtWidgets.QPushButton("Measure red + green")
        self.link_btn.clicked.connect(self.split_clicked)
        row.addWidget(self.link_btn)
        row.addWidget(info_button("track_pair"))
        row.addStretch()
        v.addLayout(row)
        self.pair_lbl = QtWidgets.QLabel()
        self.pair_lbl.setWordWrap(True)
        self.pair_lbl.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.pair_lbl.hide()
        v.addWidget(self.pair_lbl)

        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.status.setStyleSheet("color: #555")
        v.addWidget(self.status)

        box = self.settings_box = QtWidgets.QGroupBox("Settings: new track")
        f = QtWidgets.QFormLayout(box)
        self.label = QtWidgets.QComboBox(editable=True)
        self.label.addItems(tr.LABELS)
        self.channel = QtWidgets.QComboBox()
        self.refine = QtWidgets.QComboBox()
        self.refine.addItems(tr.REFINE)
        self.refine_px = QtWidgets.QSpinBox(minimum=1, maximum=50)
        self.refine_lines = QtWidgets.QSpinBox(minimum=0, maximum=50)
        self.range_mode = QtWidgets.QComboBox()
        self.range_mode.addItems(tr.RANGE)
        self.half_width = QtWidgets.QDoubleSpinBox(minimum=0, maximum=10, decimals=2, singleStep=0.05)
        self.k_sigma = QtWidgets.QDoubleSpinBox(minimum=0.5, maximum=5, decimals=1, singleStep=0.1)
        self.threshold = QtWidgets.QDoubleSpinBox(minimum=0.05, maximum=0.95, decimals=2, singleStep=0.05)
        self.edge_lines = QtWidgets.QSpinBox(minimum=0, maximum=100)
        self.bg_mode = QtWidgets.QComboBox()
        self.bg_mode.addItems(tr.BACKGROUND)
        self.bg_gap = QtWidgets.QSpinBox(minimum=0, maximum=50)
        self.bg_width = QtWidgets.QSpinBox(minimum=1, maximum=100)
        self.bg_lines = QtWidgets.QSpinBox(minimum=0, maximum=1000)
        self.msd_lags = QtWidgets.QSpinBox(minimum=2, maximum=100)
        self.region_btn = QtWidgets.QPushButton("▭ Mark region")
        self.region_btn.setCheckable(True)
        self.region_btn.setToolTip("Drag a rectangle over an empty part of the kymograph (no events): "
                                   "its mean is the background for tracks using “Marked region”")
        self.region_btn.setStyleSheet("QPushButton:checked { background: #1d5fb0; color: white }")
        self.region_btn.toggled.connect(self.set_region_marking)
        self.region_clear = QtWidgets.QToolButton(text="✕")
        self.region_clear.setToolTip("Remove the background region")
        self.region_clear.clicked.connect(lambda: self.set_region(None))
        self.region_box = QtWidgets.QWidget()
        rb = QtWidgets.QHBoxLayout(self.region_box)
        rb.setContentsMargins(0, 0, 0, 0)
        rb.addWidget(self.region_btn, 1)
        rb.addWidget(self.region_clear)
        self.region_all = QtWidgets.QPushButton("Use marked region for all tracks")
        self.region_all.setToolTip("Set Background = Marked region for every track of this kymograph "
                                   "(only the background mode changes; all other settings are kept)")
        self.region_all.clicked.connect(self.region_for_all)
        self.region_lbl = QtWidgets.QLabel()
        self.region_lbl.setWordWrap(True)
        self.region_lbl.setStyleSheet("color: #555; font-size: 11px")
        for sb in (self.refine_px, self.refine_lines, self.half_width, self.k_sigma, self.threshold,
                   self.edge_lines, self.bg_gap, self.bg_width, self.bg_lines, self.msd_lags):
            sb.setKeyboardTracking(False)
        self.half_width.setSuffix(" µm")
        for sb in (self.refine_px, self.bg_gap, self.bg_width):
            sb.setSuffix(" px")
        for sb in (self.refine_lines, self.edge_lines, self.bg_lines):
            sb.setPrefix("± ")
            sb.setSuffix(" lines")
        rows = [("Type", self.label, "track_label"),
                ("Channel", self.channel, "track_channel"),
                ("Refinement", self.refine, "track_refine"),
                ("Window ±", self.refine_px, "track_refine_px"),
                ("Lines summed", self.refine_lines, "track_refine_lines"),
                ("Spatial range", self.range_mode, "track_range"),
                ("Half-width", self.half_width, "track_range"),
                ("k (± k·σ)", self.k_sigma, "track_range"),
                ("Threshold", self.threshold, "track_range"),
                ("Edge median", self.edge_lines, "track_range"),
                ("Background", self.bg_mode, "track_bg"),
                ("Region", self.region_box, "track_bg_region"),
                ("Gap", self.bg_gap, "track_bg"),
                ("Band width", self.bg_width, "track_bg"),
                ("Bg averaged", self.bg_lines, "track_bg"),
                ("MSD fit lags", self.msd_lags, "track_msd")]
        self._rows = {}
        for text, wdg, key in rows:
            lab = QtWidgets.QLabel(text)
            f.addRow(lab, with_info(wdg, key))
            self._rows[wdg] = lab
            if wdg is self.region_box:
                f.addRow("", self.region_lbl)
                f.addRow("", self.region_all)
        for cb in (self.channel, self.refine, self.range_mode, self.bg_mode):
            cb.currentIndexChanged.connect(self.params_changed)
        self.label.currentTextChanged.connect(self.params_changed)
        for sb in (self.refine_px, self.refine_lines, self.half_width, self.k_sigma, self.threshold,
                   self.edge_lines, self.bg_gap, self.bg_width, self.bg_lines, self.msd_lags):
            sb.valueChanged.connect(self.params_changed)
        self.apply_all = QtWidgets.QPushButton("Apply these settings to all tracks")
        self.apply_all.setToolTip("The parts of red + green events keep their own channel")
        self.apply_all.clicked.connect(self.apply_to_all)
        f.addRow(self.apply_all)
        v.addWidget(box)

        scroll = QtWidgets.QScrollArea()
        scroll.setWidget(w)
        scroll.setWidgetResizable(True)
        self.panel = QtWidgets.QWidget()
        pv = QtWidgets.QVBoxLayout(self.panel)
        pv.setContentsMargins(0, 0, 0, 0)
        pv.setSpacing(0)
        head = QtWidgets.QWidget()
        head.setStyleSheet("background: #e8f0fb; border-bottom: 1px solid #c7d7ee")
        h = QtWidgets.QHBoxLayout(head)
        h.setContentsMargins(8, 2, 2, 2)
        lbl = QtWidgets.QLabel("Event tracks")
        lbl.setStyleSheet("font-weight: bold; color: #1d5fb0; border: none")
        self.close_btn = QtWidgets.QToolButton(text="Hide ▶")
        self.close_btn.setStyleSheet("border: none; color: #1d5fb0; padding: 2px 6px")
        h.addWidget(lbl)
        h.addStretch()
        h.addWidget(self.close_btn)
        pv.addWidget(head)
        pv.addWidget(scroll, 1)
        self.panel.setMinimumWidth(360)
        self.show_params(self.defaults)
        self.update_hint()

    def build_analysis(self):
        self.afig = Figure(constrained_layout=True)
        self.acanvas = FigureCanvasQTAgg(self.afig)
        self.analysis = self.acanvas
        self.analysis.setMinimumHeight(180)

    # ================================================================== kymograph
    def set_kymo(self, path, kymo):
        """A (new) kymograph is shown: load its saved tracks."""
        if self.kymo is not None and self.path == path and self.kymo.name == kymo.name:
            self.kymo = kymo
            return
        self.cancel_drawing()
        self.flush(wait=False)           # the previous kymograph is saved in the background …
        self.analyser.clear()
        if self.writer.pending(lambda key: key[1] == str(path)):
            self.writer.wait()           # … unless this one is in the same file, which is read below
        self.path, self.kymo = path, kymo
        self._kymo_message = ""
        try:
            self._n_kymos = len(kymo_io.list_kymos(path))
        except Exception:
            self._n_kymos = 1
        self._loading = True
        chans = list(kymo.images) + ["Sum"]
        self.channel.blockSignals(True)
        self.channel.clear()
        self.channel.addItems(chans)
        self.channel.blockSignals(False)
        self.pair_btn.setEnabled(all(c in kymo.images for c in tr.PAIR))
        if self.defaults.channel not in chans:
            self.defaults.channel = tr.default_channel(kymo)
        try:
            self.tracks, src = tr.load(path, kymo.name)
            msg = f"{len(self.tracks)} track(s) loaded from {src.name}" if src else ""
        except (OSError, ValueError, KeyError) as e:
            self.tracks, msg = [], f"Could not read saved tracks: {e}"
        self.renumber()                 # files saved before renumbering existed may have gaps
        try:
            self.bg_region = tr.load_region(path, kymo.name)
            self.done = tr.load_done(path, kymo.name)
        except (OSError, ValueError, KeyError):
            self.bg_region, self.done = None, False
        self.done_box.blockSignals(True)
        self.done_box.setChecked(self.done)
        self.done_box.blockSignals(False)
        self.update_region_label()
        for t in self.tracks:
            self._analyse(t)
        self._csv_due = bool(self.tracks and src and not tr.csv_path(src).is_file())   # from before the CSV
        if self.tracks:
            self._kymo_timer.start()     # write the kymograph CSV if missing or out of date
        self.selected = None
        self._loading = False
        self.show_params(self.defaults)
        self.fill_table()
        self.plot_later()
        self.show_status(msg)

    def _analyse(self, t):
        """Analyse a track in the background; analysed() gets the result. The old result stays on
        screen until then."""
        t.version = getattr(t, "version", 0) + 1
        t.busy = True
        version, kymo, job, region = t.version, self.kymo, self.snapshot(t), self.bg_region
        # the selected track first
        self.analyser.submit(t, lambda: (version, tr.analyse(kymo, job, region)),
                             prio=0 if t is self.selected else 1, max_delay=0)

    def analysed(self, t, res, err):
        if t not in self.tracks:
            return
        if err is not None:              # keep the track; show why it could not be measured
            t.result, t.busy = None, False
            self.show_status(f"Track {self.name(t)}: {err}")
        elif res[0] == t.version:        # otherwise it changed meanwhile and a newer job is waiting
            t.result, t.busy = res[1], False
        self._refresh_timer.start()

    def refresh(self):
        """New results: update everything that shows them, and write the CSV once all are there."""
        self.fill_table()
        self.draw_overlay()
        self.show_status()
        self.plot_later()
        self.schedule_csv()

    @staticmethod
    def snapshot(t):
        """A copy of a track that a thread can use while the original is edited."""
        c = copy.copy(t)
        c.clicks, c.params = [list(p) for p in t.clicks], tr.TrackParams(**vars(t.params))
        if getattr(t, "busy", False):
            c.result = None
        return c

    def show_status(self, message=None):
        """Status line: the message (None = keep), warnings of the selected track, kymograph CSV."""
        if message is not None:
            self._message = message
        r = self.selected.result if self.selected is not None else None
        warn = ["⚠ " + w for w in r.warnings] if r is not None else []
        self.status.setText("\n".join(x for x in [self._message, *warn, self._kymo_message] if x))

    def kymo_ax(self):
        return self.p.kymo_ax()

    def color(self, t):
        return self.palette[(t.event - 1) % len(self.palette)]

    # ================================================================== two-colour events
    def partner(self, t):
        return None if t is None else tr.partner(t, self.tracks)

    def two_colour(self, t):
        """True if t is a part of a red + green event: its channel is fixed."""
        return self.partner(t) is not None

    def name(self, t):
        """The number shown for a track: 3, or 3R / 3G for the parts of a two-colour event."""
        return f"{t.event}{t.params.channel[:1] if self.partner(t) is not None else ''}"

    def event_tracks(self, t):
        """The track, or both parts (red, green) of its event."""
        q = self.partner(t)
        return [t] if q is None else sorted((t, q), key=lambda x: x.params.channel != tr.PAIR[0])

    def split_clicked(self):
        """Single track: measure red and green separately. Red + green event: keep the selected colour."""
        t = self.selected
        if t is None:
            return
        q = self.partner(t)
        if q is not None:
            self.tracks.remove(q)
        else:
            if t.params.channel not in tr.PAIR:          # Sum / Blue: becomes the red part
                t.params = tr.TrackParams(**dict(vars(t.params), channel=tr.PAIR[0]))
                t.result = None
                self._analyse(t)
            q = self.snapshot(t)
            q.params.channel = tr.PAIR[1 - tr.PAIR.index(t.params.channel)]
            q.result = None
            i = self.tracks.index(t)
            self.tracks.insert(i + 1 if t.params.channel == tr.PAIR[0] else i, q)
            self._analyse(q)
        self.renumber()
        self._loading = True
        self.show_params(t.params, t.label)
        self._loading = False
        self.changed()

    def update_pair_label(self):
        """Mean intensity of the two colours of the selected event."""
        p = self.event_tracks(self.selected) if self.selected is not None else []
        show = len(p) == 2 and all(x.result is not None for x in p)
        self.pair_lbl.setVisible(show)
        if not show:
            return
        r, g = (x.result for x in p)
        same = r.lines[0] == g.lines[0] and r.lines[-1] == g.lines[-1]
        self.pair_lbl.setText(
            f"<b>Event {self.selected.event}</b>, mean intensity (photons/line): "
            f"<span style='color:{PART_COLOR['Red']}'>red <b>{np.mean(r.intensity):.1f}</b></span>, "
            f"<span style='color:{PART_COLOR['Green']}'>green <b>{np.mean(g.intensity):.1f}</b></span>"
            + ("" if same else "<br>⚠ The two colours cover different times. <i>Redraw path</i> gives "
                               "both the same path and time window."))

    def update_only(self):
        """While a red + green event is marked, make sure the kymograph shows both colours."""
        ctrl = getattr(self.p, "ctrl", None)      # not there yet while the panel is being built
        if ctrl is None:
            return
        pair = self.pair_btn.isChecked() or (self.mark_btn.isChecked() and self.replace is not None
                                             and self.two_colour(self.replace))
        only = tr.PAIR if pair and not ctrl.shows(tr.PAIR) else None
        if ctrl.only != only:
            ctrl.only = only
            self.p.schedule()

    def update_palette(self):
        """Choose the track colours that contrast best with the image as displayed now."""
        if self.p.shown is None:
            return
        flat = self.p.shown.reshape(-1, 3)              # 8-bit RGB as drawn
        if len(flat) > 20000:
            flat = flat[np.random.default_rng(0).integers(0, len(flat), 20000)]
        pal = contrast_palette(flat / 255)
        if pal != self.palette:
            self.palette = pal
            self.fill_table()
            self.plot_later()

    # ================================================================== settings
    def show_params(self, prm, label=None):
        ws = [self.label, self.channel, self.refine, self.refine_px, self.refine_lines, self.range_mode,
              self.half_width, self.k_sigma, self.threshold, self.edge_lines, self.bg_mode, self.bg_gap,
              self.bg_width, self.bg_lines, self.msd_lags]
        for w in ws:
            w.blockSignals(True)
        self.label.setCurrentText(label if label is not None else self.label.currentText() or "single")
        i = self.channel.findText(prm.channel)
        self.channel.setCurrentIndex(max(i, 0))
        self.refine.setCurrentText(prm.refine)
        self.refine_px.setValue(prm.refine_px)
        self.refine_lines.setValue(prm.refine_lines)
        self.range_mode.setCurrentText(prm.range_mode)
        self.half_width.setValue(prm.half_width_um)
        self.k_sigma.setValue(prm.k_sigma)
        self.threshold.setValue(prm.threshold)
        self.edge_lines.setValue(prm.edge_lines)
        self.bg_mode.setCurrentText(prm.bg_mode)
        self.bg_gap.setValue(prm.bg_gap_px)
        self.bg_width.setValue(prm.bg_width_px)
        self.bg_lines.setValue(prm.bg_lines)
        self.msd_lags.setValue(prm.msd_fit_lags)
        for w in ws:
            w.blockSignals(False)
        self.update_enabled()

    def read_params(self):
        return tr.TrackParams(
            channel=self.channel.currentText() or self.defaults.channel, refine=self.refine.currentText(),
            refine_px=self.refine_px.value(), refine_lines=self.refine_lines.value(),
            range_mode=self.range_mode.currentText(), half_width_um=self.half_width.value(),
            k_sigma=self.k_sigma.value(), threshold=self.threshold.value(), edge_lines=self.edge_lines.value(),
            bg_mode=self.bg_mode.currentText(), bg_gap_px=self.bg_gap.value(), bg_width_px=self.bg_width.value(),
            bg_lines=self.bg_lines.value(), msd_fit_lags=self.msd_lags.value())

    def update_enabled(self):
        mode = self.range_mode.currentIndex()
        refine_on = not self.refine.currentText().startswith("None")
        bands = self.bg_mode.currentIndex() == 0
        for w, on in ((self.refine_px, refine_on or mode == 2), (self.refine_lines, refine_on or mode == 2),
                      (self.half_width, mode == 0), (self.k_sigma, mode == 1),
                      (self.threshold, mode == 2), (self.edge_lines, mode == 2),
                      (self.bg_gap, bands), (self.bg_width, bands), (self.bg_lines, bands)):
            w.setEnabled(on)
            self._rows[w].setEnabled(on)
        self.channel.setEnabled(not self.two_colour(self.selected))

    def params_changed(self, *_):
        self.update_enabled()
        self.update_region_label()
        if self._loading:
            return
        prm = self.read_params()
        t = self.selected
        if t is None:
            self.defaults = prm
            return
        # the selected track's settings also become the defaults for the next new track
        # (not the channel of a red + green event's part)
        self.defaults = self.new_params(prm)
        for x in self.event_tracks(t):         # both colours of an event are measured the same way
            new = tr.TrackParams(**dict(vars(prm), channel=prm.channel if x is t else x.params.channel))
            x.label = self.label.currentText().strip() or "single"
            if new != x.params:
                x.params = new
                self._analyse(x)
        self.changed()

    def new_params(self, prm):
        """Copy of the settings in the panel for a new single track. While a part of a red + green
        event is selected, the channel is the last one used for single tracks."""
        prm = tr.TrackParams(**vars(prm))
        if self.two_colour(self.selected):
            prm.channel = self.defaults.channel
        return prm

    def apply_to_all(self):
        prm = self.new_params(self.read_params())
        for t in self.tracks:
            ch = t.params.channel if self.two_colour(t) else prm.channel
            t.params = tr.TrackParams(**dict(vars(prm), channel=ch))
            self._analyse(t)
        self.defaults = tr.TrackParams(**vars(prm))
        self.changed()

    # ================================================================== track list
    def changed(self):
        """Tracks or their settings changed: save (in the background) and update what is on screen."""
        if self.path and self.kymo:
            self.save()
        self.fill_table()
        if not any(t.busy and t.result is not None for t in self.tracks if hasattr(t, "busy")):
            self.draw_overlay()          # otherwise refresh() draws the new results in a moment
        self.show_status()
        self.plot_later()

    def save(self):
        """The clicks and settings are saved right away, the CSV when the results are there."""
        path, name, region, done = self.path, self.kymo.name, self.bg_region, self.done
        tracks = [self.snapshot(t) for t in self.tracks]
        self.show_status("Saving…")
        self.writer.submit(("json", str(path), name), lambda: tr.save(path, name, tracks, region, done), retry=5)
        self._csv_due = True
        self.schedule_csv()

    def schedule_csv(self, now=False):
        """Write the CSV if it is behind and every track has its result (now: also without; the missing
        results are then computed by the writer)."""
        if not self._csv_due or self.kymo is None or (
                not now and any(getattr(t, "busy", False) for t in self.tracks)):
            return
        self._csv_due = False
        path, kymo, region, done = self.path, self.kymo, self.bg_region, self.done
        tracks, others = [self.snapshot(t) for t in self.tracks], self._n_kymos > 1

        def work():
            for t in tracks:
                if t.result is None:
                    try:
                        tr.analyse(kymo, t, region)
                    except Exception:            # cannot be measured (shown in the status line): no rows
                        pass
            j = tr._find(path)
            if j is None and tracks:
                raise OSError(f"{Path(path).name}: the tracks are not saved yet")
            return tr.save_csv(j, path, kymo.name, tracks, region, done, others)
        self.writer.submit(("csv", str(path), kymo.name), work, delay=1.5, prio=1, retry=5)
        self._kymo_timer.start()

    def written(self, key, res, err):
        """A save finished (signal from the writer thread)."""
        kind, path, name = key
        if kind == "json" and err is None and path in self._done_changed:
            self._done_changed.discard(path)
            self.done_changed.emit(path)
        if self.kymo is None or (path, name) != (str(self.path), self.kymo.name):
            if err is not None:
                self.show_status(f"⚠ Could not save {Path(path).name} ({kind}): {err}")
            return
        if kind == "kymo":
            if err is not None:
                self._kymo_message = f"⚠ Could not write the kymograph CSV: {err}"
            elif res:
                self._kymo_message = f"🖼 Kymograph + display settings saved: {res}"
            self.show_status()
        elif err is not None:
            self.show_status(f"⚠ Could not save the {'tracks' if kind == 'json' else 'CSV'} "
                             f"(trying again): {err}")
        elif res is None:
            self.show_status("No tracks (file removed)")
        else:
            where = f"  ({res.parent})" if "C-Trap notes" in str(res) else ""
            self.show_status(f"Saved ✓  {res.name}{where}")

    def fill_table(self):
        """Show the tracks; only the rows that changed are filled again."""
        rows = []
        for t in self.tracks:
            r = t.result
            vals = [self.name(t), t.label]
            if r is None:
                vals += ["…" if getattr(t, "busy", False) else "–"] * 4
            else:
                cens = ("◂" if r.censored_start else "") + ("▸" if r.censored_end else "")
                vals += [f"{r.t[0] - r.line_s / 2:.2f}", f"{r.duration_s:.2f}{cens}",
                         f"{np.mean(r.intensity):.1f}", "–" if not np.isfinite(r.D) else f"{r.D:.3g}"]
            rows.append((vals, self.color(t), t.event, t.id))
        self.table.blockSignals(True)
        self.table.setUpdatesEnabled(False)
        self.table.setRowCount(len(rows))
        old = self._table_rows
        for i, row in enumerate(rows):
            if i < len(old) and old[i] == row:
                continue
            vals, col, event, tid = row
            for j, s in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(s)
                if j == 0:
                    it.setForeground(QtGui.QColor("black"))
                    it.setBackground(QtGui.QColor(col))
                    it.setToolTip(f"event {event}, track {tid} in the CSV")
                if j == 3 and ("◂" in s or "▸" in s):
                    it.setToolTip("◂/▸: the track touches the start/end of the kymograph, "
                                  "so the real event may be longer")
                self.table.setItem(i, j, it)
        self._table_rows = rows
        if self.selected in self.tracks:
            self.table.selectRow(self.tracks.index(self.selected))
        else:
            self.table.clearSelection()
        self.table.setUpdatesEnabled(True)
        self.table.blockSignals(False)
        self.update_buttons()

    def update_buttons(self):
        t = self.selected
        self.redo_btn.setEnabled(t is not None)
        self.del_btn.setEnabled(t is not None)
        linked = self.partner(t) is not None
        self.link_btn.setEnabled(t is not None and self.pair_btn.isEnabled())
        self.link_btn.setText(f"Keep only {t.params.channel.lower()}" if linked else "Measure red + green")
        self.link_btn.setToolTip("Remove the other colour of this event" if linked else
                                 "Measure this track in red and in green separately (same path and time)")
        self.settings_box.setTitle((f"Settings: event {t.event} (red and green)" if linked else
                                    f"Settings: track {self.name(t)}") if t else "Settings: new track")
        self.update_pair_label()

    def table_selected(self):
        rows = self.table.selectionModel().selectedRows()
        self.select(self.tracks[rows[0].row()] if rows else None, from_table=True)

    def select(self, t, from_table=False):
        self.selected = t
        self._loading = True
        if t is not None:
            self.show_params(t.params, t.label)
        else:
            self.show_params(self.defaults)
        self._loading = False
        self.update_region_label()
        if not from_table:
            self.fill_table()
        else:
            self.update_buttons()
        self.show_status()
        self.draw_overlay()
        self.plot_later()

    def delete_selected(self):
        t = self.selected
        if t is None:
            return
        for x in self.event_tracks(t):
            self.tracks.remove(x)
        self.renumber()
        self.selected = None
        self.show_params(self.defaults)
        self.changed()

    def renumber(self):
        """Number tracks and events 1, 2, 3 … in list order (closes the gap left by a deleted track)."""
        tr.renumber(self.tracks)

    def redraw_selected(self):
        if self.selected is None:
            return
        self.pair_btn.setChecked(False)
        self.replace = self.selected
        self.mark_btn.setChecked(True)
        self.update_hint()

    # ================================================================== marking
    def marking(self):
        return self.mark_btn.isChecked() or self.pair_btn.isChecked()

    def set_pair_marking(self, on):
        self.set_marking(on, self.mark_btn)

    def set_marking(self, on, other=None):
        """Marking switched on/off with one of the two buttons; `other` is the button to switch off."""
        if on:
            self.region_btn.setChecked(False)
            (other or self.pair_btn).setChecked(False)
            tb = self.p.canvas.nav_toolbar
            if tb.mode == "zoom rect":
                tb.zoom()
            elif tb.mode == "pan/zoom":
                tb.pan()
            self.p.canvas.setFocus()
        else:
            self.cancel_drawing(keep_button=True)
        self.update_hint()

    def update_hint(self):
        self.update_only()
        self.update_buttons()
        if self.marking():
            both = " (<b style='color:#d62728'>red</b> + <b style='color:#1a8f3c'>green</b>)"
            what = "a new event" + both if self.pair_btn.isChecked() else "a new track"
            if self.replace:
                what = f"new path for track {self.name(self.replace)}"
                if self.two_colour(self.replace):
                    what = f"new path for event {self.replace.event}" + both
            self.hint.setText(f"Marking {what}: click points along the event (left → right in time). "
                              "<b>Enter</b>, double-click or right-click = finish · <b>Backspace</b> = "
                              "remove last point · <b>Esc</b> = cancel. Scroll/pinch to zoom and drag to move "
                              "while marking.")
        else:
            self.hint.setText("Click a track on the kymograph (or in the list) to select it. "
                              "<b>Shift + scroll</b> on the plot changes the selected track's "
                              "half-width / k / threshold.<br><b>Scroll</b> or <b>pinch</b> = zoom · "
                              "<b>drag</b> = move · <b>double-click</b> empty space or <b>H</b> = "
                              "full view.")

    def cancel_drawing(self, keep_button=False):
        self.drawing = None
        self.replace = None
        for b in (self.mark_btn, self.pair_btn):
            if not keep_button and b.isChecked():
                b.blockSignals(True)
                b.setChecked(False)
                b.blockSignals(False)
        self.update_enabled()
        self.update_hint()
        self.draw_overlay()

    def finish(self):
        pts = self.drawing or []
        if not pts:
            return
        if len(pts) < 2:
            self.show_status("A track needs at least two points (start and end).")
            return
        pts = sorted(pts, key=lambda c: c[0])
        if self.replace is not None:
            new = self.event_tracks(self.replace)        # both colours get the new path
            t = self.replace
            for x in new:
                x.clicks = [list(p) for p in pts]
                x.result = None                          # shown as the clicked path until it is measured
        else:
            # a new track gets the settings shown in the panel; a red + green event is two tracks with
            # the same clicks, so both colours cover exactly the same lines
            label = self.label.currentText().strip() or "single"
            prm = self.new_params(self.read_params())
            chans = tr.PAIR if self.pair_btn.isChecked() else [prm.channel]
            event = max((x.event for x in self.tracks), default=0) + 1
            new = [tr.Track(clicks=[list(p) for p in pts], params=tr.TrackParams(**dict(vars(prm), channel=ch)),
                            label=label, event=event) for ch in chans]
            self.tracks += new
            self.renumber()
            t = new[0]
        self.drawing = None
        self.replace = None
        self.selected = t
        for x in new:
            self._analyse(x)
        self._loading = True
        self.show_params(t.params, t.label)
        self._loading = False
        self.update_hint()
        self.changed()

    # ================================================================== background region
    def set_region_marking(self, on):
        if on:
            self.mark_btn.setChecked(False)
            self.pair_btn.setChecked(False)
            tb = self.p.canvas.nav_toolbar
            if tb.mode == "zoom rect":
                tb.zoom()
            elif tb.mode == "pan/zoom":
                tb.pan()
            self.p.canvas.setFocus()
            self.hint.setText("Background region: <b>drag a rectangle</b> over a part of the kymograph "
                              "without events (bare DNA or empty buffer, as you prefer). <b>Esc</b> = cancel.")
        else:
            self._region_drag = None
            self.update_hint()

    def _data_xy(self, event):
        """Mouse position in data coordinates, clipped to the visible kymograph (also outside it)."""
        ax = self.kymo_ax()
        t, x = ax.transData.inverted().transform((event.x, event.y))
        (a, b), (c, d) = sorted(ax.get_xlim()), sorted(ax.get_ylim())
        return float(np.clip(t, a, b)), float(np.clip(x, c, d))

    def finish_region(self, event):
        (t0, x0), (t1, x1) = self._region_drag, self._data_xy(event)
        self._region_drag = None
        if self._region_rect is not None:
            self._region_rect.remove()
            self._region_rect = None
        k = self.kymo
        # lines whose centre and pixels whose centre lie inside the rectangle
        (la, lb), (pa, pb) = tr.to_index(k, sorted([t0, t1]), sorted([x0, x1]))
        l0, l1 = int(max(np.ceil(la), 0)), int(min(np.floor(lb), k.num_lines - 1))
        p0, p1 = int(max(np.ceil(pa), 0)), int(min(np.floor(pb), k.num_pixels - 1))
        self.region_btn.setChecked(False)
        if l1 < l0 or p1 < p0:
            self.show_status("The background region must contain at least one pixel of one line: "
                                "drag a larger rectangle.")
            self.draw_overlay()
            return
        self.set_region([l0, l1, p0, p1])

    def set_region(self, region):
        self.bg_region = region
        for t in self.tracks:
            if t.params.bg_mode == "Marked region":
                self._analyse(t)
        self.update_region_label()
        self.changed()

    def region_for_all(self):
        """Background = Marked region for every track; nothing else changes."""
        for t in self.tracks:
            if t.params.bg_mode != "Marked region":
                t.params.bg_mode = "Marked region"
                self._analyse(t)
        self.defaults.bg_mode = "Marked region"
        self._loading = True
        self.bg_mode.setCurrentText("Marked region")
        self._loading = False
        self.update_enabled()
        self.changed()
        if self.bg_region is None:
            self.show_status("No region marked yet: press ▭ Mark region.")

    def update_region_label(self):
        has = self.bg_region is not None and self.kymo is not None
        self.region_clear.setEnabled(has)
        if not has:
            self.region_lbl.setText("No region marked.")
            return
        k = self.kymo
        l0, l1, p0, p1 = self.bg_region
        ch = (self.selected.params.channel if self.selected else self.channel.currentText()) or self.defaults.channel
        b, sem = tr.region_background(k, ch, self.bg_region)
        t0 = tr.kymo_time_origin(k)
        self.region_lbl.setText(
            f"{t0 + l0 * k.line_time_s:.1f}–{t0 + (l1 + 1) * k.line_time_s:.1f} s × "
            f"{p0 * k.pixel_size_um:.2f}–{(p1 + 1) * k.pixel_size_um:.2f} µm "
            f"({l1 - l0 + 1} lines × {p1 - p0 + 1} px).<br>{ch}: <b>{b:.3f} ± {sem:.3f}</b> photons/px/line")

    # ================================================================== mouse / keys
    def _usable(self, event):
        ax = self.kymo_ax()
        return (self.enabled and self.kymo is not None and ax is not None and event.inaxes is ax
                and not self.p.canvas.nav_toolbar.mode)

    def on_press(self, event):
        """Left button: remembered here; on release it is a click (mark a point / select a track)
        unless the mouse was dragged, which pans the view instead."""
        self._last_input = time.monotonic()
        if not self._usable(event):
            return
        self.p.canvas.setFocus()
        if self.region_btn.isChecked():
            if event.button == 1:
                self._region_drag = (float(event.xdata), float(event.ydata))
            return
        marking = self.marking()
        if event.button == 3 and marking:
            self.finish()
        elif event.button == 1 and event.dblclick:
            self._pan = None
            if marking:
                self.finish()
            elif self.pick(event) is None:
                self.full_view()
        elif event.button == 1:
            ax = self.kymo_ax()
            self._pan = dict(x=event.x, y=event.y, data=(float(event.xdata), float(event.ydata)),
                             xlim=ax.get_xlim(), ylim=ax.get_ylim(), moved=False)

    def on_release(self, event):
        if self._region_drag is not None:
            self.finish_region(event)
            return
        p, self._pan = self._pan, None
        if p is None or event.button != 1:
            return
        if p["moved"]:
            self.p.canvas.unsetCursor()
            self._history_timer.start()
        elif self.marking():
            self.drawing = (self.drawing or []) + [list(p["data"])]
            self.draw_marks()
        else:
            self.select(self.pick(event, p["x"], p["y"]))

    def done_toggled(self, on):
        if self.kymo is None or not self.path:
            return
        self.done = bool(on)
        self._done_changed.add(str(self.path))      # the file list shows it once it is saved
        self.changed()

    def lines_toggled(self, on):
        QtCore.QSettings().setValue("show_track_lines", bool(on))
        self.draw_overlay()

    def pick(self, event, x=None, y=None):
        """The track whose centre line passes closest to the click (within PICK_PX), or None.

        While the tracks are hidden nothing can be picked (a click then deselects)."""
        if not self.show_lines.isChecked():
            return None
        ax = self.kymo_ax()
        x = event.x if x is None else x
        y = event.y if y is None else y
        best, best_d = None, PICK_PX * self.p.canvas.device_pixel_ratio
        for t in self.tracks:
            r = t.result
            if r is None:
                continue
            yy = np.where(np.isfinite(r.position_um), r.position_um, (r.guide + 0.5) * r.pixel_um)
            xy = ax.transData.transform(np.column_stack([r.t, yy]))
            d = np.hypot(xy[:, 0] - x, xy[:, 1] - y).min()
            if d < best_d:
                best, best_d = t, d
        return best

    def on_motion(self, event):
        self._last_input = time.monotonic()
        if self._region_drag is not None and event.x is not None:
            t, x = self._data_xy(event)
            t0, x0 = self._region_drag
            if self._region_rect is None:
                self._region_rect = Rectangle((t0, x0), 0, 0, fill=False, ls="--", lw=1.5, ec="white",
                                              path_effects=OUTLINE)
                self.kymo_ax().add_patch(self._region_rect)
            self._region_rect.set_bounds(min(t0, t), min(x0, x), abs(t - t0), abs(x - x0))
            self.p.canvas.draw_idle()
            return
        p = self._pan
        if p is not None and event.x is not None:
            dx, dy = event.x - p["x"], event.y - p["y"]
            if not p["moved"] and np.hypot(dx, dy) > DRAG_PX * self.p.canvas.device_pixel_ratio:
                p["moved"] = True
                self.p.canvas.setCursor(QtCore.Qt.ClosedHandCursor)
            if p["moved"]:
                ax = self.kymo_ax()
                (x0, x1), (y0, y1) = p["xlim"], p["ylim"]
                sx = (x1 - x0) / ax.bbox.width
                sy = (y1 - y0) / ax.bbox.height
                self.set_view((x0 - dx * sx, x1 - dx * sx), (y0 - dy * sy, y1 - dy * sy))
                return
        if not (self.marking() and self.drawing and self._rubber is not None):
            return
        if event.inaxes is not self.kymo_ax():
            return
        last = self.drawing[-1]
        self._rubber.set_data([last[0], event.xdata], [last[1], event.ydata])
        self.show_marks()

    # ================================================================== zoom / pan
    def _full_limits(self):
        e = self.p._extent            # (t start, t end, position end, 0) as passed to imshow
        return (e[0], e[1]), (e[2], e[3])

    @staticmethod
    def _clamp(lim, full, min_width):
        """Keep the window lim inside full (same orientation as lim) and at least min_width wide."""
        flip = lim[0] > lim[1]
        a, b = sorted(lim)
        f0, f1 = sorted(full)
        w = min(max(b - a, min_width), f1 - f0)
        c = (a + b) / 2
        a = min(max(c - w / 2, f0), f1 - w)
        return (a + w, a) if flip else (a, a + w)

    def set_view(self, xlim=None, ylim=None):
        self._last_input = time.monotonic()
        ax = self.kymo_ax()
        if ax is None or self.p._extent is None:
            return
        fx, fy = self._full_limits()
        k = self.kymo
        if xlim is not None:
            ax.set_xlim(self._clamp(xlim, fx, 5 * k.line_time_s))
        if ylim is not None:
            ax.set_ylim(self._clamp(ylim, fy, 5 * k.pixel_size_um))
        self.p.canvas.draw_idle()

    def zoom(self, factor, center, time=True, position=True):
        """Zoom by factor (< 1 = in) keeping the data point center under the mouse."""
        ax = self.kymo_ax()
        cx, cy = center
        (x0, x1), (y0, y1) = ax.get_xlim(), ax.get_ylim()
        self.set_view((cx - (cx - x0) * factor, cx + (x1 - cx) * factor) if time else None,
                      (cy - (cy - y0) * factor, cy + (y1 - cy) * factor) if position else None)
        self._history_timer.start()     # one entry in the toolbar's ← → history per zoom gesture

    def full_view(self):
        fx, fy = self._full_limits()
        self.set_view(fx, fy)
        self.p.canvas.nav_toolbar.push_current()

    def eventFilter(self, obj, ev):
        """Trackpad / mouse wheel on the kymograph (only while the event tracks are shown):

        scroll up/down → zoom time and position around the mouse (⌥ Alt: time only,
        ⌘/Ctrl: position only); scroll sideways → move along time; pinch → zoom.
        Shift + scroll is left to on_scroll (track range). Over the trace below: time only."""
        typ = ev.type()
        if (obj is not self.p.canvas or typ not in (QtCore.QEvent.Wheel, QtCore.QEvent.NativeGesture)
                or not self.enabled or self.kymo is None or self.kymo_ax() is None
                or self.p._extent is None):
            return super().eventFilter(obj, ev)
        if typ == QtCore.QEvent.NativeGesture and ev.gestureType() != QtCore.Qt.ZoomNativeGesture:
            return super().eventFilter(obj, ev)
        pos = ev.position() if typ == QtCore.QEvent.Wheel else ev.localPos()
        x, y = self.p.canvas.mouseEventCoords(pos)
        ax = self.kymo_ax()
        over = [a for a in self.p.fig.axes if a.bbox.contains(x, y)]
        if not over:
            return super().eventFilter(obj, ev)
        on_kymo = ax in over
        cx = ax.transData.inverted().transform((x, y))[0]
        cy = ax.transData.inverted().transform((x, y))[1] if on_kymo else np.mean(ax.get_ylim())
        if typ == QtCore.QEvent.NativeGesture:            # pinch: value() = change of magnification
            self.zoom(1 / max(1 + ev.value(), 0.2), (cx, cy), position=on_kymo)
            return True
        mods = ev.modifiers()
        if mods & QtCore.Qt.ShiftModifier:
            return super().eventFilter(obj, ev)           # → on_scroll (track range)
        dx, dy = ev.angleDelta().x(), ev.angleDelta().y()
        if abs(dx) > abs(dy):
            x0, x1 = ax.get_xlim()
            d = -(x1 - x0) * dx / 1200
            self.set_view((x0 + d, x1 + d), None)
            self._history_timer.start()
        elif dy:
            alt, ctrl = bool(mods & QtCore.Qt.AltModifier), bool(mods & QtCore.Qt.ControlModifier)
            self.zoom(0.9985 ** dy, (cx, cy), time=not ctrl, position=on_kymo and not alt)
        return True

    def on_key(self, event):
        k = event.key
        self._last_input = time.monotonic()
        if not self.enabled:
            return
        if k == "escape" and self.region_btn.isChecked():
            self.region_btn.setChecked(False)
        elif k == "t":
            self.mark_btn.toggle()
        elif k == "e" and self.pair_btn.isEnabled():
            self.pair_btn.toggle()
        elif k in ("h", "0"):
            self.full_view()
        elif self.marking():
            if k == "enter":
                self.finish()
            elif k == "backspace" and self.drawing:
                self.drawing.pop()
                self.draw_marks()
            elif k == "escape":
                if self.drawing:
                    self.drawing = None
                    self.replace = None
                    self.update_hint()
                    self.draw_overlay()
                else:
                    self.mark_btn.setChecked(False)
                    self.pair_btn.setChecked(False)
        elif k in ("delete", "backspace") and self.selected is not None:
            self.delete_selected()
        elif k == "escape":
            self.select(None)

    def on_scroll(self, event):
        if not self.enabled or event.key != "shift" or self.selected is None or event.inaxes is not self.kymo_ax():
            return
        step = 1 if event.button == "up" else -1
        mode = self.selected.params.range_mode
        if mode == tr.RANGE[0]:
            self.half_width.setValue(self.half_width.value() + step * self.kymo.pixel_size_um)
        elif mode == tr.RANGE[1]:
            self.k_sigma.setValue(self.k_sigma.value() + step * 0.2)
        else:
            self.threshold.setValue(self.threshold.value() - step * 0.05)   # lower threshold = wider

    # ================================================================== drawing
    def draw_overlay(self, ax=None, draw=True, new_image=False):
        """Draw tracks on the kymograph axes (called after every redraw of the kymograph)."""
        for a in self._artists:
            try:
                a.remove()
            except (ValueError, AttributeError, NotImplementedError):
                pass
        self._artists = []
        self.make_marks(ax or self.kymo_ax())
        ax = ax or self.kymo_ax()
        if ax is None or self.kymo is None:
            return
        if not self.enabled:
            if draw:
                self.p.canvas.draw_idle()
            return
        if new_image:
            self.update_palette()         # the image was (re)drawn: pick colours that stand out
        xlim, ylim = ax.get_xlim(), ax.get_ylim()
        A = self._artists
        for t in (self.tracks if self.show_lines.isChecked() else []):
            r = t.result
            col = self.color(t)
            if r is None:                    # not measured yet: the clicked path
                A += ax.plot(*zip(*sorted(t.clicks)), "--", color=col, lw=1.2, path_effects=OUTLINE)
                continue
            sel = t is self.selected
            q = self.partner(t)
            green = q is not None and t.params.channel == tr.PAIR[1]
            lw = 1.6 if sel or (q is not None and q is self.selected) else 1.1
            y = np.where(np.isfinite(r.position_um), r.position_um, np.nan)
            if sel:
                lo = r.lo * r.pixel_um
                hi = (r.hi + 1) * r.pixel_um
                A.append(ax.fill_between(r.t, lo, hi, step="mid", color=col, alpha=0.15, lw=0))
                for edge in (lo, hi):
                    A += ax.step(r.t, edge, where="mid", color=col, lw=0.8, alpha=0.9)
                if t.params.bg_mode == tr.BACKGROUND[0]:
                    g, w = t.params.bg_gap_px, t.params.bg_width_px
                    for e0, e1 in ((lo - (g + w) * r.pixel_um, lo - g * r.pixel_um),
                                   (hi + g * r.pixel_um, hi + (g + w) * r.pixel_um)):
                        A.append(ax.fill_between(r.t, e0, e1, step="mid", facecolor="none", edgecolor=col,
                                                 alpha=0.6, lw=0, hatch="///"))
                cx, cy = zip(*t.clicks)
                A += ax.plot(cx, cy, "x", color=col, ms=7, mew=2, path_effects=OUTLINE)
            A += ax.plot(r.t, y, color=col, lw=lw, ls=(0, (4, 2.5)) if green else "-",
                         solid_capstyle="round", dash_capstyle="butt",
                         path_effects=[pe.Stroke(linewidth=lw + 2.2, foreground="black", alpha=0.85),
                                       pe.Normal()])
            if green and q.result is not None and q.clicks[0] != t.clicks[0]:      # connect the starts of the two parts
                A += ax.plot([q.result.t[0], r.t[0]], [self.end_y(q.result, 0), self.end_y(r, 0)], ":",
                             color=col, lw=1.2, path_effects=OUTLINE)
            # number at the start; for a green part at the end, so 3R and 3G never cover each other
            ypos = np.where(np.isfinite(r.position_um), r.position_um, (r.guide + 0.5) * r.pixel_um)
            A.append(ax.add_artist(TrackLabel(
                r.t, ypos, self.name(t), at_end=green, color="black", fontsize=8 if not sel else 9,
                fontweight="bold", bbox=dict(boxstyle="round,pad=0.2", fc=col, ec="black" if not sel else "white",
                                             lw=0.8 if not sel else 1.5))))
        if self.bg_region is not None and self.show_lines.isChecked():
            k = self.kymo
            l0, l1, p0, p1 = self.bg_region
            t0 = tr.kymo_time_origin(k)
            ta, tb = t0 + l0 * k.line_time_s, t0 + (l1 + 1) * k.line_time_s
            xa, xb = p0 * k.pixel_size_um, (p1 + 1) * k.pixel_size_um
            A.append(ax.add_patch(Rectangle((ta, xa), tb - ta, xb - xa, fill=False, ls="--", lw=1.2,
                                            ec="white", path_effects=OUTLINE, clip_on=True)))
            A.append(ax.text(ta, xa, " background", color="white", fontsize=7, va="top", ha="left",
                             clip_on=True, path_effects=OUTLINE))
        ax.set_xlim(xlim)
        ax.set_ylim(ylim)
        if draw:
            self.p.canvas.draw_idle()

    # The clicked points and the rubber band are drawn on top of a saved picture of the figure
    # ("blitting"), so moving the mouse while marking does not redraw the kymograph.
    def make_marks(self, ax):
        for m in self._marks:
            try:
                m.remove()
            except (ValueError, AttributeError, NotImplementedError):
                pass
        self._marks, self._rubber = [], None
        if ax is None or not self.drawing or not self.enabled:
            return
        lim = ax.get_xlim(), ax.get_ylim()
        dx, dy = zip(*sorted(self.drawing, key=lambda c: c[0]))
        self._marks = ax.plot(dx, dy, "o-", color="white", mfc="#1d5fb0", mec="white", ms=6, lw=1.4,
                              path_effects=OUTLINE, animated=True)
        self._rubber, = ax.plot([], [], "--", color="white", lw=1.2, path_effects=OUTLINE, animated=True)
        self._marks.append(self._rubber)
        ax.set_xlim(lim[0])
        ax.set_ylim(lim[1])

    def draw_marks(self):
        """The clicked points changed."""
        self.make_marks(self.kymo_ax())
        self.show_marks()

    def show_marks(self, restore=True):
        if self._marks_bg is None:
            self.p.canvas.draw_idle()        # on_draw comes back here
            return
        if restore:
            self.p.canvas.restore_region(self._marks_bg)
        for m in self._marks:
            m.axes.draw_artist(m)
        if restore:
            self.p.canvas.blit(self.p.fig.bbox)

    def on_draw(self, event):
        """The figure was drawn: keep the picture while marking and put the marks on it."""
        if not self.marking():
            self._marks_bg = None
            return
        self._marks_bg = self.p.canvas.copy_from_bbox(self.p.fig.bbox)
        self.show_marks(restore=False)

    @staticmethod
    def end_y(r, e):
        """Position (µm) of the first (e = 0) or last (e = -1) refined centre of a track."""
        y = r.position_um[np.isfinite(r.position_um)]
        return y[e] if len(y) else (r.guide[e] + 0.5) * r.pixel_um

    def plot_later(self):
        """Redraw the plots below the kymograph after a short pause (they are slow to draw)."""
        self._plot_timer.start(150)

    def plot_when_idle(self):
        """Draw the plots, but not while a track is being clicked or the mouse is in use."""
        wait = (1.5 if self.marking() else 0.3) - (time.monotonic() - self._last_input)
        if self.drawing or self._pan is not None or wait > 0:
            self._plot_timer.start(int(max(wait, 0.3) * 1000))
        elif self.enabled:
            self.plot_analysis()

    def plot_analysis(self):
        fig = self.afig
        fig.clear()
        t = self.selected
        if t is None or t.result is None:
            msg = ("Measuring…" if t is not None and getattr(t, "busy", False) else
                   "Select a track to see its position, intensity, profile and MSD." if self.tracks
                   else "No tracks yet: press “✎ Mark new track” (or T on the plot) and click along an event.")
            fig.text(0.5, 0.5, msg, ha="center", va="center", color="#777")
            self.acanvas.draw_idle()
            return
        r = t.result
        col = on_white(self.color(t))
        if self.partner(t) is not None:       # parts of a red + green event: in their own colour
            col = PART_COLOR.get(t.params.channel, col)
        ax1, ax2, ax3, ax4 = fig.subplots(1, 4, width_ratios=[1.4, 1.4, 1, 1])
        # position
        ax1.fill_between(r.t, r.lo * r.pixel_um, (r.hi + 1) * r.pixel_um, step="mid", color=col, alpha=0.25,
                         lw=0, label="range")
        ax1.plot(r.t, (r.guide + 0.5) * r.pixel_um, "--", color="#888", lw=0.8, label="clicked path")
        ax1.plot(r.t, r.position_um, color="k", lw=0.8, label="refined")
        # the other colour of a red + green event, in the position, intensity and profile plots
        q = self.partner(t)
        q = q if q is not None and q.result is not None else None
        if q is not None:
            o, ocol = q.result, PART_COLOR.get(q.params.channel, "#555")
            ax1.plot(o.t, o.position_um, color=ocol, lw=1, ls="--", label=f"{self.name(q)} refined")
        ax1.invert_yaxis()
        ax1.set_xlabel("Time (s)")
        ax1.set_ylabel("Position (µm)")
        ax1.legend(fontsize=7, loc="best")
        # intensity
        ax2.plot(r.t, r.intensity, color=col, lw=0.6, alpha=0.8, label="per line")
        if len(r.t) >= 11:
            ax2.plot(r.t, uniform_filter1d(r.intensity, 11, mode="nearest"), color="k", lw=1,
                     label="mean of ±5 lines")
        ax2.plot(r.t, r.n_px * r.bg_per_px, ":", color="#888", lw=1, label="background in range")
        if q is not None:
            smooth = len(o.t) >= 11
            ax2.plot(o.t, o.intensity, color=ocol, lw=0.6, alpha=0.35)
            ax2.plot(o.t, uniform_filter1d(o.intensity, 11, mode="nearest") if smooth else o.intensity,
                     color=ocol, lw=1.2, ls="--", label=self.name(q) + (", mean of ±5 lines" if smooth else ""))
        ax2.axhline(0, color="#ccc", lw=0.6)
        ax2.set_xlabel("Time (s)")
        ax2.set_ylabel("Photons per line (bg-subtracted)")
        ax2.legend(fontsize=7, loc="best")
        # profile
        dum = r.profile_d * r.pixel_um
        ax3.step(dum, r.profile, where="mid", color=col)
        if q is not None:
            ax3.step(o.profile_d * o.pixel_um, o.profile, where="mid", color=ocol, ls="--", lw=1)
        ax3.axhline(r.profile_bg, color="#888", ls=":", lw=1)
        hw = np.mean(r.n_px) / 2 * r.pixel_um
        ax3.axvspan(-hw, hw, color=col, alpha=0.15)
        ax3.set_xlabel("Distance from centre (µm)")
        ax3.set_ylabel("Mean photons / px / line")
        if np.isfinite(r.sigma_px):
            ax3.text(0.02, 0.97, f"σ = {r.sigma_px * r.pixel_um * 1000:.0f} nm\nrange ≈ ±{hw:.2f} µm",
                     transform=ax3.transAxes, fontsize=7, va="top",
                     bbox=dict(fc="white", ec="none", alpha=0.8, pad=1))
        # MSD
        if len(r.lag_s):
            K = r.fit_lags
            ax4.plot(r.lag_s, r.msd, "o", ms=2.5, color="#999")
            ax4.plot(r.lag_s[:K], r.msd[:K], "o", ms=3.5, color=col)
            if np.isfinite(r.D):
                xx = np.array([0, r.lag_s[min(len(r.lag_s), 3 * K) - 1]])
                ax4.plot(xx, 2 * r.D * xx + r.offset, "k-", lw=1)
                ax4.text(0.97, 0.03, f"D = {r.D:.3g} µm²/s\nσ_loc = {r.sigma_loc_um * 1000:.0f} nm\n"
                         f"fit: first {K} lags", transform=ax4.transAxes, fontsize=7, va="bottom", ha="right",
                         bbox=dict(fc="white", ec="none", alpha=0.8, pad=1))
            ax4.set_xlim(0, r.lag_s[min(len(r.lag_s), 3 * max(K, 4)) - 1] * 1.05)
            ok = r.msd[: 3 * max(K, 4)]
            ok = ok[np.isfinite(ok)]
            if len(ok):
                ax4.set_ylim(min(0, ok.min()), ok.max() * 1.15 + 1e-6)
        ax4.set_xlabel("Lag τ (s)")
        ax4.set_ylabel("MSD (µm²)")
        cens = " · starts at kymograph start" * r.censored_start + " · ends at kymograph end" * r.censored_end
        fig.suptitle(f"Track {self.name(t)} ({t.label}), {t.params.channel}: {r.t[0] - r.line_s / 2:.2f}–"
                     f"{r.t[-1] + r.line_s / 2:.2f} s ({r.duration_s:.2f} s, {len(r.lines)} lines), "
                     f"mean I = {np.mean(r.intensity):.1f} photons/line{cens}", fontsize=9)
        for a in (ax1, ax2, ax3, ax4):
            a.tick_params(labelsize=7)
            a.xaxis.label.set_size(8)
            a.yaxis.label.set_size(8)
            a.grid(alpha=0.2)
        self.acanvas.draw_idle()

    # ================================================================== export
    def display_changed(self):
        """The kymograph's display settings changed (connected by the panel)."""
        if self.tracks:
            self._kymo_timer.start()

    def flush(self, wait=True):
        """Hand everything that is not saved yet to the writer (before switching kymograph); with wait,
        return when it is on disk (when quitting and before files are moved)."""
        self.schedule_csv(now=True)
        if self._kymo_timer.isActive():
            self.sync_kymo_csv()
        if wait:
            self.writer.wait()

    def _json_path(self):
        return tr._find(self.path)

    def saved_display(self):
        """Display settings saved with this kymograph's CSV (None if there is none)."""
        j = self._json_path() if self.path and self.kymo is not None else None
        if j is None or not self.tracks:
            return None
        path = tr.kymo_csv_path(j, self.kymo.name, self._n_kymos)
        header = tr.read_kymo_header(path)
        self._kymo_saved[str(path)] = header
        try:
            return tr.display_from_header(header) if header else None
        except (KeyError, ValueError):
            return None

    def sync_kymo_csv(self):
        """Write (or remove) the kymograph CSV in the background if it is out of date."""
        self._kymo_timer.stop()
        if self.kymo is None or not self.path or not self.p.ctrl.processed:
            return
        h5, kymo, n_kymos, saved, has_tracks = self.path, self.kymo, self._n_kymos, self._kymo_saved, bool(self.tracks)
        header = tr.kymo_header(Path(h5).name, kymo, self.p.ctrl.settings())

        def work():
            j = tr._find(h5)
            if j is None:                    # no tracks left in this .h5: remove its kymograph CSVs
                if has_tracks:
                    raise OSError("the tracks are not saved yet")
                for d in (tr.sidecar_path(h5), tr.fallback_path(h5)):
                    for f in d.parent.glob(d.name.replace(".tracks.json", ".kymo*.csv")):
                        f.unlink()
                saved.clear()
                return None
            path = tr.kymo_csv_path(j, kymo.name, n_kymos)
            if not has_tracks:
                path.unlink(missing_ok=True)
                saved.pop(str(path), None)
                return None
            if str(path) not in saved:
                saved[str(path)] = tr.read_kymo_header(path)
            if saved[str(path)] == header:
                return None
            tr.write_kymo_csv(path, header, kymo)
            saved[str(path)] = header
            return path.name
        self.writer.submit(("kymo", str(h5), kymo.name), work, prio=2, retry=5)

    def reveal_csv(self):
        if not self.path:
            return
        self.flush()
        for j in (tr.sidecar_path(self.path), tr.fallback_path(self.path)):
            c = tr.csv_path(j)
            if c.is_file():
                QtCore.QProcess.startDetached("open", ["-R", str(c)])
                return
        self.show_status("No CSV yet: it is written when this file has tracks.")
