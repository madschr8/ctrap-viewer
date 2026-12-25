"""Kymograph tab: reconstructed kymograph with processing, contrast and a force/distance trace."""

import matplotlib
import numpy as np
import tifffile
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg, NavigationToolbar2QT
from matplotlib.figure import Figure
from PyQt5 import QtCore, QtWidgets

import kymo_io
from tracking_ui import TrackTool
from widgets import VerticalButton, ImageControls, copy_button, add_controls, info_button, show_help, show_text, with_info


def scroll_panel(widget, width=260):
    """Settings column: a header with a Hide button above the scrollable controls.

    The main window connects `box.hide_btn` to hide all settings panels."""
    scroll = QtWidgets.QScrollArea()
    scroll.setWidget(widget)
    scroll.setWidgetResizable(True)
    box = QtWidgets.QWidget()
    v = QtWidgets.QVBoxLayout(box)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(0)
    head = QtWidgets.QWidget()
    head.setStyleSheet("background: #e8f0fb; border-bottom: 1px solid #c7d7ee")
    h = QtWidgets.QHBoxLayout(head)
    h.setContentsMargins(8, 2, 2, 2)
    lbl = QtWidgets.QLabel("Settings")
    lbl.setStyleSheet("font-weight: bold; color: #1d5fb0; border: none")
    box.hide_btn = QtWidgets.QToolButton(text="◀ Hide")
    box.hide_btn.setToolTip("Hide the settings to give the plot more room (Ctrl/⌘+2)")
    box.hide_btn.setStyleSheet("border: none; color: #1d5fb0; padding: 2px 6px")
    box.hide_btn.setCursor(QtCore.Qt.PointingHandCursor)
    h.addWidget(lbl)
    h.addStretch()
    h.addWidget(box.hide_btn)
    v.addWidget(head)
    v.addWidget(scroll, 1)
    box.setMinimumWidth(width)
    return box


def figure_area(parent):
    fig = Figure(constrained_layout=True)
    canvas = FigureCanvasQTAgg(fig)
    toolbar = NavigationToolbar2QT(canvas, parent)
    canvas.nav_toolbar = toolbar
    w = QtWidgets.QWidget()
    lay = QtWidgets.QVBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(toolbar)
    lay.addWidget(canvas)
    return fig, canvas, w


class KymoPanel(QtWidgets.QWidget):
    rendered = QtCore.pyqtSignal()   # the displayed image changed (used by the Channels tab)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.item = None
        self.kymo = None
        self._extent = None
        self.shown = None                # the image as drawn (8-bit RGB)

        self._timer = QtCore.QTimer(self, singleShot=True, interval=25)
        self._timer.timeout.connect(self.redraw)

        self.fig, self.canvas, right = figure_area(self)
        self._ax = None
        self.tracks = TrackTool(self)
        self.tracks_btn = QtWidgets.QToolButton(text="✎ Event tracks")
        self.tracks_btn.setCheckable(True)
        self.tracks_btn.setToolTip("Mark binding events / condensates and measure intensity, dwell time and MSD")
        self.tracks_btn.setStyleSheet("QToolButton { padding: 3px 8px; font-weight: bold; color: #1d5fb0 }"
                                      "QToolButton:checked { background: #1d5fb0; color: white }")
        self.tracks_btn.toggled.connect(self.show_tracks)
        self.tracks.close_btn.clicked.connect(lambda: self.tracks_btn.setChecked(False))
        self.canvas.nav_toolbar.addSeparator()
        self.canvas.nav_toolbar.addWidget(self.tracks_btn)

        panel = QtWidgets.QWidget()
        pl = QtWidgets.QVBoxLayout(panel)
        self.title_lbl = QtWidgets.QLabel("Select a kymograph in the list on the left.")
        self.title_lbl.setWordWrap(True)
        self.title_lbl.setStyleSheet("font-weight: bold")
        pl.addWidget(self.title_lbl)
        pipe = QtWidgets.QPushButton("ⓘ  How the image is computed")
        pipe.clicked.connect(lambda: show_help("pipeline", self))
        pl.addWidget(pipe)

        self.ctrl = ImageControls(self)
        self.ctrl.processing_changed.connect(self.reprocess)
        self.ctrl.display_changed.connect(self.schedule)
        self.ctrl.display_changed.connect(self.tracks.display_changed)
        self.ctrl.processing_changed.connect(self.tracks.display_changed)
        form = add_controls(pl, self.ctrl)

        self.trace = QtWidgets.QComboBox()
        self.trace.currentIndexChanged.connect(self.schedule)
        form.addRow("Trace below", with_info(self.trace, "trace"))

        row = QtWidgets.QHBoxLayout()
        b1 = QtWidgets.QPushButton("Save figure…")
        b1.clicked.connect(self.save_figure)
        b2 = QtWidgets.QPushButton("Export TIFF…")
        b2.setToolTip("Export processed photon counts (one page per channel) as 32-bit TIFF")
        b2.clicked.connect(self.export_tiff)
        b3 = QtWidgets.QPushButton("File info")
        b3.clicked.connect(lambda: self.item and show_text(self, "File contents",
                                                            kymo_io.describe(self.item.path)))
        for b in (b1, b2, b3):
            row.addWidget(b)
        pl.addWidget(copy_button(self.fig))
        row.addWidget(info_button("export"))
        pl.addLayout(row)

        self.info_lbl = QtWidgets.QLabel()
        self.info_lbl.setWordWrap(True)
        self.info_lbl.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        pl.addWidget(self.info_lbl)
        pl.addStretch()

        split = self.split = QtWidgets.QSplitter()
        self.settings_area = scroll_panel(panel)
        split.addWidget(self.settings_area)
        vsplit = self.vsplit = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        vsplit.addWidget(right)
        vsplit.addWidget(self.tracks.analysis)
        vsplit.setStretchFactor(0, 1)
        vsplit.setSizes([700, 260])
        split.addWidget(vsplit)
        split.addWidget(self.tracks.panel)
        split.setStretchFactor(1, 1)
        split.setStretchFactor(2, 0)
        # shown instead of the settings column when it is hidden (main window connects it)
        self.settings_strip = VerticalButton("Show settings")
        self.settings_strip.setToolTip("Show the settings (Ctrl/⌘+2)")
        self.settings_strip.hide()
        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self.settings_strip)
        outer.addWidget(split, 1)
        self.show_tracks(False)
        self.tracks_btn.setChecked(QtCore.QSettings().value("show_tracks", False, type=bool))

    def show_tracks(self, on):
        """Show/hide the event-track column and the analysis plots below the kymograph."""
        QtCore.QSettings().setValue("show_tracks", bool(on))
        self.tracks.panel.setVisible(on)
        self.tracks.analysis.setVisible(on)
        self.tracks.enabled = bool(on)
        if not on:
            self.tracks.mark_btn.setChecked(False)
            self.tracks.pair_btn.setChecked(False)
        if self.kymo is not None:
            self.tracks.draw_overlay(new_image=True)

    def kymo_ax(self):
        return self._ax

    # ---------- loading
    def show_item(self, item):
        new_file = self.item is None or self.item.path != item.path
        self.kymo = kymo_io.load_kymo(item.path, item.name)
        self.item = item
        if new_file:
            prev = self.trace.currentText()
            self.trace.blockSignals(True)
            self.trace.clear()
            self.trace.addItems(["None"] + kymo_io.list_traces(item.path))
            i = self.trace.findText(prev)
            self.trace.setCurrentIndex(max(i, 0))
            self.trace.blockSignals(False)
        k = self.kymo
        self.title_lbl.setText(k.name)
        totals = ", ".join(f"{c}: {im.sum():,}" for c, im in k.images.items())
        self.info_lbl.setText(
            f"{k.num_pixels} px × {k.num_lines} lines\n"
            f"Pixel size {k.pixel_size_um * 1000:.0f} nm, pixel dwell {k.pixel_time_s * 1e3:.3f} ms\n"
            f"Line time {k.line_time_s * 1e3:.2f} ms, total {k.num_lines * k.line_time_s:.1f} s\n"
            f"Total photons – {totals}")
        self.ctrl.set_available(k.images)
        self._extent = None
        self.tracks.set_kymo(item.path, k)
        saved = self.tracks.saved_display()
        if saved:       # a kymograph with tracks opens as it was saved (see the .kymo.csv)
            self.ctrl.apply_settings(saved)
            self.ctrl.process(k.images, auto=False)
            self.ctrl.apply_limits(saved)
            self.schedule()
        else:
            self.reprocess(auto=True)

    def reprocess(self, *_, auto=False):
        if self.kymo:
            self.ctrl.process(self.kymo.images, auto=auto)
            self.schedule()

    def schedule(self, *_):
        self._timer.start()

    # ---------- drawing
    def redraw(self):
        processed = self.ctrl.processed
        if not processed:
            return
        k = self.kymo
        img, cmap = self.ctrl.current_image()
        if img is None:
            return
        npx, nl = next(iter(processed.values())).shape
        # time axis relative to the kymograph start; line i spans
        # [start of line i, start of line i + line time]
        t_start = (k.line_start_ns[0] - k.start_ns) / 1e9
        t_end = t_start + nl * self.ctrl.tbin.value() * k.line_time_s
        x_end = npx * self.ctrl.pbin.value() * k.pixel_size_um

        # keep the user's zoom through every settings change (also binning, which changes the
        # extent slightly); only a newly opened kymograph (self._extent is None) starts at full view
        prev = None
        if self.fig.axes and self._extent is not None:
            ax0 = self.fig.axes[0]
            prev = (ax0.get_xlim(), ax0.get_ylim(), self._extent)

        self.fig.clear()
        trace_key = self.trace.currentText()
        if trace_key and trace_key != "None":
            ax, axt = self.fig.subplots(2, 1, sharex=True, height_ratios=[3, 1])
        else:
            ax, axt = self.fig.subplots(1, 1), None

        extent = (t_start, t_end, x_end, 0)
        # 8-bit RGB: twice as fast to draw (zoom, pan) as decimal numbers, and looks the same
        if cmap is None:
            self.shown = (np.clip(img, 0, 1) * 255 + 0.5).astype(np.uint8)
        else:
            self.shown = matplotlib.colormaps[cmap](np.clip(img, 0, 1), bytes=True)[..., :3]
        ax.imshow(self.shown, aspect="auto", interpolation="nearest", extent=extent)
        ax.set_ylabel("Position (µm)")
        ax.set_title(k.name + ("  (red + green while marking)" if self.ctrl.only else ""))
        if axt is None:
            ax.set_xlabel("Time (s)")
        else:
            t, v = kymo_io.load_trace(self.item.path, trace_key, k.start_ns, k.stop_ns)
            axt.plot(t, v, lw=1, color="#257de0")
            axt.set_xlabel("Time (s)")
            unit = " (pN)" if trace_key.startswith("Force") else " (µm)"
            axt.set_ylabel(trace_key.split("/")[-1] + unit)
            axt.grid(alpha=0.25)
        ax.set_xlim(t_start, t_end)   # full view = the kymograph (no margin from the trace plot)
        tb = self.canvas.nav_toolbar
        tb.update()           # the old axes are gone: forget their view history
        tb.push_current()     # so the toolbar's Home button returns to the full kymograph
        if prev:
            (x0, x1), (y0, y1), old = prev
            full = np.allclose((x0, x1), old[:2]) and np.allclose((y0, y1), old[2:])
            if not full:      # was zoomed in: keep that view (a full view follows the new extent)
                ax.set_xlim(x0, x1)
                ax.set_ylim(y0, y1)
                tb.push_current()
        self._extent = extent
        self._ax = ax
        self.tracks.draw_overlay(ax, draw=False, new_image=True)
        self.canvas.draw_idle()
        self.rendered.emit()

    def overlay_image(self):
        """(image, cmap, first line start ns, duration s, position extent µm, name) as displayed."""
        if not self.ctrl.processed or self.kymo is None:
            return None
        img, cmap = self.ctrl.current_image()
        if img is None:
            return None
        k = self.kymo
        npx, nl = next(iter(self.ctrl.processed.values())).shape
        return (img, cmap, int(k.line_start_ns[0]), nl * self.ctrl.tbin.value() * k.line_time_s,
                npx * self.ctrl.pbin.value() * k.pixel_size_um, k.name)

    # ---------- export
    def save_figure(self):
        p, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save figure", "kymograph.png", "PNG (*.png);;PDF (*.pdf);;SVG (*.svg);;TIFF (*.tif)")
        if p:
            self.fig.savefig(p, dpi=300)

    def export_tiff(self):
        processed = self.ctrl.processed
        if not processed:
            return
        p, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Export TIFF", "kymograph.tif", "TIFF (*.tif)")
        if not p:
            return
        chans = list(processed)
        stack = np.stack([processed[c] for c in chans]).astype(np.float32)
        tifffile.imwrite(p, stack, imagej=True, metadata={"axes": "CYX", "Labels": chans})
