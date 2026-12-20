"""Event-track tool for the Kymograph tab: mark tracks by clicking, show them on the kymograph,
list them, edit their settings and plot position / intensity / profile / MSD of the selected one.

The computations are in tracking.py; this file is only the user interface.
"""

import sys
import threading
from pathlib import Path

import matplotlib
import matplotlib.colors as mcolors
import matplotlib.patheffects as pe
import numpy as np
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle
from PyQt5 import QtCore, QtGui, QtWidgets

import kymo_io
import tracking as tr
from widgets import info_button, with_info

# Track colours: vivid, mutually distinct candidates. For every image shown, the ones that
# contrast best with the colours actually on screen are used (see TrackTool.update_palette), and
# all lines/labels get a black outline so they stay visible on any colormap.
CANDIDATES = ["#00e5ff", "#ffee00", "#ff2bd6", "#00ff6a", "#ffffff", "#3d8bff", "#ff8c00",
              "#b388ff", "#c6ff00", "#ff1744"]
N_COLORS = 6
PICK_PX = 10          # a click within this many screen points of a track selects it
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


class TrackTool(QtCore.QObject):
    """Owns the tracks of the kymograph shown in a KymoPanel.

    panel.kymo_ax() must return the kymograph axes, panel.kymo the Kymo, panel.canvas the canvas."""
    kymo_written = QtCore.pyqtSignal(str)       # from the writer thread: message for the status line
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
        # the CSV (all lines of all tracks) is written shortly after the last change, not on every
        # Shift+scroll step
        self._csv_pending = None
        self._csv_timer = QtCore.QTimer(self, singleShot=True, interval=1000)
        self._csv_timer.timeout.connect(self.write_csv)
        # the kymograph CSV (photon counts + display settings): written in a thread when the
        # kymograph has tracks and the display settings differ from the saved ones
        self._kymo_timer = QtCore.QTimer(self, singleShot=True, interval=2000)
        self._kymo_timer.timeout.connect(self.sync_kymo_csv)
        self._kymo_thread = None
        self._kymo_saved = {}           # path -> header last written / read
        self._n_kymos = 1
        self.kymo_written.connect(lambda msg: self.status.setText(self.status.text().split("\n🖼")[0]
                                                                  + "\n🖼 " + msg))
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
        for i, tip in enumerate(["Track number (colour on the plot)", "Type label", "Start time (s)",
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
        self.del_btn.setToolTip("Delete the selected track (Delete key on the plot)")
        self.del_btn.clicked.connect(self.delete_selected)
        exp = QtWidgets.QPushButton("Show CSV")
        exp.setToolTip("Show the automatically saved <file>.tracks.csv in Finder")
        exp.clicked.connect(self.reveal_csv)
        for b in (self.redo_btn, self.del_btn, exp):
            row.addWidget(b)
        row.addWidget(info_button("track_export"))
        v.addLayout(row)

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
        self.flush()                     # finish the CSVs of the previous kymograph
        self.path, self.kymo = path, kymo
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
        if self.tracks and src and not tr.csv_path(src).is_file():
            self.schedule_csv(src)       # tracks saved before the CSV existed
        if self.tracks:
            self._kymo_timer.start()     # write the kymograph CSV if missing or out of date
        self.selected = None
        self._loading = False
        self.show_params(self.defaults)
        self.fill_table()
        self.plot_analysis()
        self.status.setText(msg)

    def _analyse(self, t):
        try:
            tr.analyse(self.kymo, t, self.bg_region)
        except Exception as e:          # keep the track; show why it could not be measured
            t.result = None
            self.status.setText(f"Track {t.id}: {e}")

    def kymo_ax(self):
        return self.p.kymo_ax()

    def color(self, t):
        return self.palette[(t.id - 1) % len(self.palette)]

    def update_palette(self):
        """Choose the track colours that contrast best with the image as displayed now."""
        try:
            img, cmap = self.p.ctrl.current_image()
        except Exception:
            img = None
        if img is None:
            return
        img = np.asarray(img)
        flat = img.reshape(-1, 3) if cmap is None else img.reshape(-1)
        if len(flat) > 20000:
            flat = flat[np.random.default_rng(0).choice(len(flat), 20000, replace=False)]
        rgb = np.clip(flat, 0, 1) if cmap is None else matplotlib.colormaps[cmap](np.clip(flat, 0, 1))[:, :3]
        pal = contrast_palette(rgb)
        if pal != self.palette:
            self.palette = pal
            self.fill_table()
            self.plot_analysis()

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
        self.defaults = tr.TrackParams(**vars(prm))
        t.params = prm
        t.label = self.label.currentText().strip() or "single"
        self._analyse(t)
        self.changed()

    def apply_to_all(self):
        prm = self.read_params()
        for t in self.tracks:
            t.params = tr.TrackParams(**vars(prm))
            self._analyse(t)
        self.defaults = tr.TrackParams(**vars(prm))
        self.changed()

    # ================================================================== track list
    def changed(self, save=True):
        """Tracks or their settings changed: save, update table, overlay and analysis plots."""
        if save and self.path and self.kymo:
            try:
                p = tr.save(self.path, self.kymo.name, self.tracks, self.bg_region, self.done)
                self.schedule_csv(p)
                self.status.setText(f"Saved ✓  {p.name}" + (f"  ({p.parent})" if p and "C-Trap notes" in str(p) else "")
                                    if p else "No tracks (file removed)")
            except OSError as e:
                self.status.setText(f"Could not save tracks: {e}")
        if self.selected is not None and self.selected.result is not None and self.selected.result.warnings:
            self.status.setText(self.status.text() + "\n⚠ " + "\n⚠ ".join(self.selected.result.warnings))
        self.fill_table()
        self.draw_overlay()
        self.plot_analysis()

    def fill_table(self):
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.tracks))
        for i, t in enumerate(self.tracks):
            r = t.result
            vals = [str(t.id), t.label]
            if r is None:
                vals += ["–"] * 4
            else:
                cens = ("◂" if r.censored_start else "") + ("▸" if r.censored_end else "")
                vals += [f"{r.t[0] - r.line_s / 2:.2f}", f"{r.duration_s:.2f}{cens}",
                         f"{np.mean(r.intensity):.1f}", "–" if not np.isfinite(r.D) else f"{r.D:.3g}"]
            for j, s in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(s)
                if j == 0:
                    it.setForeground(QtGui.QColor("black"))
                    it.setBackground(QtGui.QColor(self.color(t)))
                if j == 3 and r is not None and (r.censored_start or r.censored_end):
                    it.setToolTip("◂/▸: the track touches the start/end of the kymograph, "
                                  "so the real event may be longer")
                self.table.setItem(i, j, it)
        if self.selected in self.tracks:
            self.table.selectRow(self.tracks.index(self.selected))
        else:
            self.table.clearSelection()
        self.table.blockSignals(False)
        has = self.selected is not None
        self.redo_btn.setEnabled(has)
        self.del_btn.setEnabled(has)
        self.settings_box.setTitle(f"Settings: track {self.selected.id}" if has else "Settings: new track")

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
            self.redo_btn.setEnabled(t is not None)
            self.del_btn.setEnabled(t is not None)
            self.settings_box.setTitle(f"Settings: track {t.id}" if t else "Settings: new track")
        warn = t.result.warnings if t is not None and t.result is not None else []
        base = self.status.text().split("\n⚠")[0]
        self.status.setText(base + ("\n⚠ " + "\n⚠ ".join(warn) if warn else ""))
        self.draw_overlay()
        self.plot_analysis()

    def delete_selected(self):
        t = self.selected
        if t is None:
            return
        self.tracks.remove(t)
        self.renumber()
        self.selected = None
        self.show_params(self.defaults)
        self.changed()

    def renumber(self):
        """Number the tracks 1, 2, 3 … in list order (closes the gap left by a deleted track)."""
        for i, t in enumerate(self.tracks, 1):
            t.id = i

    def redraw_selected(self):
        if self.selected is None:
            return
        self.replace = self.selected
        self.mark_btn.setChecked(True)
        self.update_hint()

    # ================================================================== marking
    def set_marking(self, on):
        if on and self.region_btn.isChecked():
            self.region_btn.setChecked(False)
        if on:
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
        if self.mark_btn.isChecked():
            what = f"new path for track {self.replace.id}" if self.replace else "a new track"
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
        if not keep_button and self.mark_btn.isChecked():
            self.mark_btn.blockSignals(True)
            self.mark_btn.setChecked(False)
            self.mark_btn.blockSignals(False)
        self.update_hint()
        self.draw_overlay()

    def finish(self):
        pts = self.drawing or []
        if not pts:
            return
        if len(pts) < 2:
            self.status.setText("A track needs at least two points (start and end).")
            return
        pts = sorted(pts, key=lambda c: c[0])
        if self.replace is not None:
            t = self.replace
            t.clicks = pts
        else:
            # a new track gets the settings shown in the panel
            t = tr.Track(clicks=pts, params=self.read_params(),
                         label=self.label.currentText().strip() or "single",
                         id=max([x.id for x in self.tracks], default=0) + 1)
            self.tracks.append(t)
        self._analyse(t)
        self.drawing = None
        self.replace = None
        self.selected = t
        self._loading = True
        self.show_params(t.params, t.label)
        self._loading = False
        self.update_hint()
        self.changed()

    # ================================================================== background region
    def set_region_marking(self, on):
        if on:
            if self.mark_btn.isChecked():
                self.mark_btn.setChecked(False)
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
            self.status.setText("The background region must contain at least one pixel of one line: "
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
            self.status.setText(self.status.text() + "\nNo region marked yet: press ▭ Mark region.")

    def update_region_label(self):
        has = self.bg_region is not None and self.kymo is not None
        self.region_clear.setEnabled(has)
        if not has:
            self.region_lbl.setText("No region marked.")
            return
        k = self.kymo
        l0, l1, p0, p1 = self.bg_region
        ch = (self.selected.params.channel if self.selected else self.channel.currentText()) or self.defaults.channel
        b, sem = tr.region_background(tr.channel_image(k, ch), self.bg_region)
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
        if not self._usable(event):
            return
        self.p.canvas.setFocus()
        if self.region_btn.isChecked():
            if event.button == 1:
                self._region_drag = (float(event.xdata), float(event.ydata))
            return
        marking = self.mark_btn.isChecked()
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
        elif self.mark_btn.isChecked():
            self.drawing = (self.drawing or []) + [list(p["data"])]
            self.draw_overlay()
        else:
            self.select(self.pick(event, p["x"], p["y"]))

    def done_toggled(self, on):
        if self.kymo is None or not self.path:
            return
        self.done = bool(on)
        self.changed()
        self.done_changed.emit(str(self.path))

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
        if not (self.mark_btn.isChecked() and self.drawing and self._rubber is not None):
            return
        if event.inaxes is not self.kymo_ax():
            return
        last = self.drawing[-1]
        self._rubber.set_data([last[0], event.xdata], [last[1], event.ydata])
        self.p.canvas.draw_idle()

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
        if not self.enabled:
            return
        if k == "escape" and self.region_btn.isChecked():
            self.region_btn.setChecked(False)
        elif k == "t":
            self.mark_btn.toggle()
        elif k in ("h", "0"):
            self.full_view()
        elif self.mark_btn.isChecked():
            if k == "enter":
                self.finish()
            elif k == "backspace" and self.drawing:
                self.drawing.pop()
                self.draw_overlay()
            elif k == "escape":
                if self.drawing:
                    self.drawing = None
                    self.replace = None
                    self.update_hint()
                    self.draw_overlay()
                else:
                    self.mark_btn.setChecked(False)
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
        self._rubber = None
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
            if r is None:
                continue
            col = self.color(t)
            sel = t is self.selected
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
            A += ax.plot(r.t, y, color=col, lw=1.6 if sel else 1.1, solid_capstyle="round",
                         path_effects=[pe.Stroke(linewidth=(1.6 if sel else 1.1) + 2.2, foreground="black",
                                                 alpha=0.85), pe.Normal()])
            A.append(ax.text(r.t[0], y[np.isfinite(y)][0] if np.isfinite(y).any() else r.guide[0] * r.pixel_um,
                             f"{t.id}", color="black", fontsize=8 if not sel else 9, fontweight="bold",
                             ha="right", va="center", clip_on=True,
                             bbox=dict(boxstyle="round,pad=0.2", fc=col, ec="black" if not sel else "white",
                                       lw=0.8 if not sel else 1.5)))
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
        if self.drawing:
            dx, dy = zip(*sorted(self.drawing, key=lambda c: c[0]))
            A += ax.plot(dx, dy, "o-", color="white", mfc="#1d5fb0", mec="white", ms=6, lw=1.4,
                         path_effects=OUTLINE)
            self._rubber, = ax.plot([], [], "--", color="white", lw=1.2, path_effects=OUTLINE)
            A.append(self._rubber)
        ax.set_xlim(xlim)
        ax.set_ylim(ylim)
        if draw:
            self.p.canvas.draw_idle()

    def plot_analysis(self):
        fig = self.afig
        fig.clear()
        t = self.selected
        if t is None or t.result is None:
            msg = ("Select a track to see its position, intensity, profile and MSD." if self.tracks
                   else "No tracks yet: press “✎ Mark new track” (or T on the plot) and click along an event.")
            fig.text(0.5, 0.5, msg, ha="center", va="center", color="#777")
            self.acanvas.draw_idle()
            return
        r = t.result
        col = on_white(self.color(t))
        ax1, ax2, ax3, ax4 = fig.subplots(1, 4, width_ratios=[1.4, 1.4, 1, 1])
        # position
        ax1.fill_between(r.t, r.lo * r.pixel_um, (r.hi + 1) * r.pixel_um, step="mid", color=col, alpha=0.25,
                         lw=0, label="range")
        ax1.plot(r.t, (r.guide + 0.5) * r.pixel_um, "--", color="#888", lw=0.8, label="clicked path")
        ax1.plot(r.t, r.position_um, color="k", lw=0.8, label="refined")
        ax1.invert_yaxis()
        ax1.set_xlabel("Time (s)")
        ax1.set_ylabel("Position (µm)")
        ax1.legend(fontsize=7, loc="best")
        # intensity
        ax2.plot(r.t, r.intensity, color=col, lw=0.6, alpha=0.8, label="per line")
        if len(r.t) >= 11:
            from scipy.ndimage import uniform_filter1d
            ax2.plot(r.t, uniform_filter1d(r.intensity, 11, mode="nearest"), color="k", lw=1,
                     label="mean of ±5 lines")
        ax2.plot(r.t, r.n_px * r.bg_per_px, ":", color="#888", lw=1, label="background in range")
        ax2.axhline(0, color="#ccc", lw=0.6)
        ax2.set_xlabel("Time (s)")
        ax2.set_ylabel("Photons per line (bg-subtracted)")
        ax2.legend(fontsize=7, loc="best")
        # profile
        dum = r.profile_d * r.pixel_um
        ax3.step(dum, r.profile, where="mid", color=col)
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
        fig.suptitle(f"Track {t.id} ({t.label}), {t.params.channel}: {r.t[0] - r.line_s / 2:.2f}–"
                     f"{r.t[-1] + r.line_s / 2:.2f} s ({r.duration_s:.2f} s, {len(r.lines)} lines), "
                     f"mean I = {np.mean(r.intensity):.1f} photons/line{cens}", fontsize=9)
        for a in (ax1, ax2, ax3, ax4):
            a.tick_params(labelsize=7)
            a.xaxis.label.set_size(8)
            a.yaxis.label.set_size(8)
            a.grid(alpha=0.2)
        self.acanvas.draw_idle()

    # ================================================================== export
    def schedule_csv(self, json_path):
        self._csv_pending = (json_path, self.path, self.kymo.name, list(self.tracks), self.bg_region, self.done)
        self._csv_timer.start()
        self._kymo_timer.start()

    def display_changed(self):
        """The kymograph's display settings changed (connected by the panel)."""
        if self.tracks:
            self._kymo_timer.start()

    def flush(self):
        """Write pending CSVs now (before switching kymograph and when quitting)."""
        self.write_csv()
        if self._kymo_timer.isActive():
            self.sync_kymo_csv()
        if self._kymo_thread is not None:
            self._kymo_thread.join()

    def _json_path(self):
        for j in (tr.sidecar_path(self.path), tr.fallback_path(self.path)):
            if j.is_file():
                return j
        return None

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
        self._kymo_timer.stop()
        if self.kymo is None or not self.path or not self.p.ctrl.processed:
            return
        j = self._json_path()
        if j is None:                    # no tracks left in this .h5: remove its kymograph CSVs
            for d in (tr.sidecar_path(self.path), tr.fallback_path(self.path)):
                for f in d.parent.glob(d.name.replace(".tracks.json", ".kymo*.csv")):
                    f.unlink()
            return
        path = tr.kymo_csv_path(j, self.kymo.name, self._n_kymos)
        if not self.tracks:
            if path.is_file():
                path.unlink()
            self._kymo_saved.pop(str(path), None)
            return
        header = tr.kymo_header(Path(self.path).name, self.kymo, self.p.ctrl.settings())
        if str(path) not in self._kymo_saved:
            self._kymo_saved[str(path)] = tr.read_kymo_header(path)
        if self._kymo_saved[str(path)] == header:
            return
        if self._kymo_thread is not None:
            self._kymo_thread.join()
        self._kymo_saved[str(path)] = header
        kymo = self.kymo

        def work():
            try:
                tr.write_kymo_csv(path, header, kymo)
                self.kymo_written.emit(f"Kymograph + display settings saved: {path.name}")
            except Exception as e:
                self._kymo_saved.pop(str(path), None)
                print(f"Could not write {path}: {e}", file=sys.stderr)
                self.kymo_written.emit(f"Could not write the kymograph CSV: {e}")

        self._kymo_thread = threading.Thread(target=work, daemon=True)
        self._kymo_thread.start()

    def write_csv(self):
        self._csv_timer.stop()
        job, self._csv_pending = self._csv_pending, None
        if job is None:
            return
        try:
            tr.save_csv(*job)
        except OSError as e:
            self.status.setText(self.status.text() + f"\nCould not write the CSV: {e}")

    def reveal_csv(self):
        self.write_csv()
        if not self.path:
            return
        for j in (tr.sidecar_path(self.path), tr.fallback_path(self.path)):
            c = tr.csv_path(j)
            if c.is_file():
                QtCore.QProcess.startDetached("open", ["-R", str(c)])
                return
        self.status.setText("No CSV yet: it is written when this file has tracks.")
