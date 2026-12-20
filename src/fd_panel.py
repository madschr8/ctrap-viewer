"""Force-distance tab: FD curves (and force/distance vs time) for FD Curve and Marker items."""

from pathlib import Path

import numpy as np
from matplotlib.colors import LinearSegmentedColormap
from matplotlib import colormaps
from PyQt5 import QtCore, QtWidgets
from scipy.ndimage import uniform_filter1d

import fd_models
import kymo_io
from kymo_panel import figure_area, scroll_panel
from widgets import VerticalButton
from widgets import copy_button, info_button, show_text, with_info

# categorical slots (validated reference palette), assigned in fixed order
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
STRETCH, RELAX = SERIES[0], SERIES[1]
INK = "#191919"
MUTED = "#9c9c9c"
TIME_CMAP = LinearSegmentedColormap.from_list(
    "time_blues", colormaps["Blues"](np.linspace(0.3, 1.0, 256)))


def direction(d, smooth=5):
    """+1 where the distance increases (stretching), −1 where it decreases (relaxing)."""
    if len(d) < 3:
        return np.ones_like(d)
    g = np.gradient(uniform_filter1d(d, min(smooth, len(d))))
    return np.where(g >= 0, 1, -1)


class FDPanel(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.item = None
        self.fd = None
        self.pinned = []          # list of (label, FD)
        self.fit_result = None

        self._timer = QtCore.QTimer(self, singleShot=True, interval=25)
        self._timer.timeout.connect(self.redraw)
        self.fig, self.canvas, right = figure_area(self)

        panel = QtWidgets.QWidget()
        pl = QtWidgets.QVBoxLayout(panel)
        self.title_lbl = QtWidgets.QLabel("Select an FD curve or marker in the list on the left.")
        self.title_lbl.setWordWrap(True)
        self.title_lbl.setStyleSheet("font-weight: bold")
        pl.addWidget(self.title_lbl)

        form = QtWidgets.QFormLayout()
        self.force_ch = QtWidgets.QComboBox()
        self.dist_ch = QtWidgets.QComboBox()
        self.force_ch.activated.connect(lambda _: self.reload())
        self.dist_ch.activated.connect(lambda _: self.reload())
        form.addRow("Force channel", with_info(self.force_ch, "fd_channels"))
        form.addRow("Distance channel", with_info(self.dist_ch, "fd_channels"))
        self.view = QtWidgets.QComboBox()
        self.view.addItems(["Force vs distance", "Force and distance vs time"])
        self.view.currentIndexChanged.connect(self.schedule)
        form.addRow("Plot", self.view)
        self.color = QtWidgets.QComboBox()
        self.color.addItems(["Colour by time", "Stretch / relax", "Single colour"])
        self.color.currentIndexChanged.connect(self.schedule)
        form.addRow("Colour", with_info(self.color, "fd_color"))
        self.offset = QtWidgets.QCheckBox("Subtract force offset")
        self.offset.toggled.connect(self.schedule)
        form.addRow("", with_info(self.offset, "fd_offset"))
        pl.addLayout(form)

        # --- eWLC model
        box = QtWidgets.QGroupBox("eWLC model (Odijk)")
        box.setCheckable(True)
        box.setChecked(False)
        box.toggled.connect(self.schedule)
        self.model_box = box
        g = QtWidgets.QFormLayout(box)

        def dspin(val, lo, hi, step, dec, suffix):
            s = QtWidgets.QDoubleSpinBox(minimum=lo, maximum=hi, singleStep=step, decimals=dec, value=val)
            s.setSuffix(suffix)
            s.valueChanged.connect(self.schedule)
            return s

        self.Lc = dspin(16.5, 0.1, 100, 0.1, 2, " µm")
        self.Lp = dspin(50, 1, 500, 1, 1, " nm")
        self.S = dspin(1500, 10, 1e5, 50, 0, " pN")
        self.kT = dspin(fd_models.KT_25C, 1, 10, 0.01, 2, " pN·nm")
        self.fmin = dspin(1.0, 0.0, 200, 0.5, 1, " pN")
        self.fmax = dspin(30.0, 0.5, 200, 1, 1, " pN")
        g.addRow("Contour length Lc", self.Lc)
        g.addRow("Persistence length Lp", self.Lp)
        g.addRow("Stretch modulus S", self.S)
        g.addRow("kT", self.kT)
        g.addRow("Fit from", self.fmin)
        g.addRow("Fit to", self.fmax)
        fit_btn = QtWidgets.QPushButton("Fit to current curve")
        fit_btn.clicked.connect(self.fit)
        g.addRow(with_info(fit_btn, "ewlc"))
        self.fit_lbl = QtWidgets.QLabel()
        self.fit_lbl.setWordWrap(True)
        self.fit_lbl.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        g.addRow(self.fit_lbl)
        pl.addWidget(box)

        # --- overlays
        ov = QtWidgets.QGroupBox("Compare curves")
        ol = QtWidgets.QVBoxLayout(ov)
        self.pin_list = QtWidgets.QListWidget()
        self.pin_list.setMaximumHeight(110)
        ol.addWidget(self.pin_list)
        r = QtWidgets.QHBoxLayout()
        pin = QtWidgets.QPushButton("Pin current")
        pin.setToolTip("Keep this curve on the plot while you look at others")
        pin.clicked.connect(self.pin_current)
        rm = QtWidgets.QPushButton("Remove")
        rm.clicked.connect(self.remove_pin)
        clr = QtWidgets.QPushButton("Clear")
        clr.clicked.connect(self.clear_pins)
        for b in (pin, rm, clr):
            r.addWidget(b)
        r.addWidget(info_button("fd_pin"))
        ol.addLayout(r)
        pl.addWidget(ov)

        row = QtWidgets.QHBoxLayout()
        b1 = QtWidgets.QPushButton("Save figure…")
        b1.clicked.connect(self.save_figure)
        b2 = QtWidgets.QPushButton("Export CSV…")
        b2.clicked.connect(self.export_csv)
        b3 = QtWidgets.QPushButton("Calibration")
        b3.clicked.connect(self.show_calibration)
        for b in (b1, b2, b3):
            row.addWidget(b)
        pl.addLayout(row)
        pl.addWidget(copy_button(self.fig))

        self.info_lbl = QtWidgets.QLabel()
        self.info_lbl.setWordWrap(True)
        self.info_lbl.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        pl.addWidget(self.info_lbl)
        pl.addStretch()

        split = QtWidgets.QSplitter()
        self.settings_area = scroll_panel(panel)
        split.addWidget(self.settings_area)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        # shown instead of the settings column when it is hidden (main window connects it)
        self.settings_strip = VerticalButton("Show settings")
        self.settings_strip.setToolTip("Show the settings (Ctrl/⌘+2)")
        self.settings_strip.hide()
        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self.settings_strip)
        outer.addWidget(split, 1)

    # ---------- loading
    def show_item(self, item):
        if self.item is None or self.item.path != item.path:
            force, dist = kymo_io.list_fd_channels(item.path)
            for combo, opts, default in ((self.force_ch, force, kymo_io.DEFAULT_FORCE),
                                         (self.dist_ch, dist, kymo_io.DEFAULT_DISTANCE)):
                prev = combo.currentText() or default
                combo.clear()
                combo.addItems(opts)
                i = combo.findText(prev)
                combo.setCurrentIndex(i if i >= 0 else max(combo.findText(default), 0))
        self.item = item
        self.reload()

    def reload(self):
        if not self.item:
            return
        it = self.item
        self.fd = kymo_io.load_item_fd(it, self.force_ch.currentText(), self.dist_ch.currentText())
        fd = self.fd
        self.title_lbl.setText(f"{it.group}: {it.name}")
        self.fit_result = None
        self.fit_lbl.setText("")
        if len(fd.force_pN):
            self.info_lbl.setText(
                f"{len(fd.force_pN)} points over {it.duration_s:.1f} s "
                f"({len(fd.force_pN) / max(it.duration_s, 1e-9):.1f} Hz)\n"
                f"Distance {np.nanmin(fd.distance_um):.2f} – {np.nanmax(fd.distance_um):.2f} µm\n"
                f"Force {np.nanmin(fd.force_pN):.2f} – {np.nanmax(fd.force_pN):.2f} pN")
        else:
            self.info_lbl.setText("No force/distance samples in this time range.")
        self.schedule()

    def schedule(self, *_):
        self._timer.start()

    # ---------- data helpers
    def corrected_force(self, fd):
        F = fd.force_pN
        if self.offset.isChecked() and len(F) > 5:
            d = fd.distance_um
            low = d <= np.nanpercentile(d, 5)
            F = F - np.nanmedian(F[low])
        return F

    def model_params(self):
        return self.Lc.value(), self.Lp.value(), self.S.value(), self.kT.value()

    # ---------- drawing
    def redraw(self):
        if self.fd is None:
            return
        fd = self.fd
        F = self.corrected_force(fd)
        self.fig.clear()
        if self.view.currentIndex() == 0:
            self._draw_fd(fd, F)
        else:
            self._draw_time(fd, F)
        self.canvas.draw_idle()

    def _draw_fd(self, fd, F):
        ax = self.fig.subplots()
        d = fd.distance_um
        for i, (label, p) in enumerate(self.pinned):
            ax.plot(p.distance_um, self.corrected_force(p), lw=1.5, color=SERIES[(i + 2) % len(SERIES)],
                    label=label, alpha=0.9)
        mode = self.color.currentIndex()
        if mode == 0 and len(d):
            ax.plot(d, F, lw=0.8, color=MUTED, zorder=1)
            sc = ax.scatter(d, F, c=fd.time_s, cmap=TIME_CMAP, s=10, zorder=2, linewidths=0,
                            label=self.item.name if self.pinned else None)
            cb = self.fig.colorbar(sc, ax=ax, pad=0.01)
            cb.set_label("Time (s)")
        elif mode == 1 and len(d):
            ax.plot(d, F, lw=0.8, color=MUTED, zorder=1)
            dirn = direction(d)
            for sel, col, lab in ((dirn > 0, STRETCH, "stretch"), (dirn < 0, RELAX, "relax")):
                if sel.any():
                    ax.scatter(d[sel], F[sel], s=10, color=col, zorder=2, linewidths=0, label=lab)
        else:
            ax.plot(d, F, lw=1.5, color=INK, marker="o", ms=2.5, label=self.item.name)

        if self.model_box.isChecked():
            Lc, Lp, S, kT = self.model_params()
            fhi = max(np.nanmax(F) if len(F) else 30, self.fmax.value())
            # the model does not describe overstretching (~60 pN), so stop below it
            ff = np.linspace(0.3, min(fhi, 55), 400)
            lab = "eWLC fit" if self.fit_result is not None else "eWLC model"
            ax.plot(fd_models.odijk_distance(ff, Lc, Lp, S, kT), ff, ls="--", lw=1.5, color=INK,
                    label=f"{lab}: Lc={Lc:.2f} µm, Lp={Lp:.0f} nm, S={S:.0f} pN", zorder=3)
            ax.axhspan(self.fmin.value(), self.fmax.value(), color="#eeeeee", zorder=0, lw=0)

        ax.set_xlabel(f"{fd.distance_key.split('/')[-1]} (µm)")
        ax.set_ylabel(f"{fd.force_key.split('/')[-1]} (pN)")
        ax.set_title(self.item.name)
        ax.grid(alpha=0.25)
        if ax.get_legend_handles_labels()[0]:
            ax.legend(fontsize=8, frameon=False, loc="upper left")

    def _draw_time(self, fd, F):
        axf, axd = self.fig.subplots(2, 1, sharex=True)
        axf.plot(fd.time_s, F, lw=1.5, color=SERIES[0])
        axd.plot(fd.time_s, fd.distance_um, lw=1.5, color=SERIES[0])
        axf.set_ylabel(f"{fd.force_key.split('/')[-1]} (pN)")
        axd.set_ylabel(f"{fd.distance_key.split('/')[-1]} (µm)")
        axd.set_xlabel("Time (s)")
        axf.set_title(self.item.name)
        for a in (axf, axd):
            a.grid(alpha=0.25)

    # ---------- actions
    def fit(self):
        if self.fd is None:
            return
        F = self.corrected_force(self.fd)
        try:
            p, err, n = fd_models.fit_odijk(self.fd.distance_um, F, self.fmin.value(), self.fmax.value(),
                                            p0=(self.Lc.value(), self.Lp.value(), self.S.value()),
                                            kT=self.kT.value())
        except Exception as e:
            self.fit_lbl.setText(f"Fit failed: {e}")
            return
        for w, v in zip((self.Lc, self.Lp, self.S), p):
            w.blockSignals(True)
            w.setValue(v)
            w.blockSignals(False)
        self.fit_result = (p, err, n)
        self.fit_lbl.setText(
            f"{n} points, {self.fmin.value():g}–{self.fmax.value():g} pN\n"
            f"Lc = {p[0]:.3f} ± {err[0]:.3f} µm\n"
            f"Lp = {p[1]:.1f} ± {err[1]:.1f} nm\n"
            f"S = {p[2]:.0f} ± {err[2]:.0f} pN")
        self.model_box.setChecked(True)
        self.schedule()

    def pin_current(self):
        if self.fd is None:
            return
        label = self.item.name
        self.pinned.append((label, self.fd))
        self.pin_list.addItem(label)
        self.schedule()

    def remove_pin(self):
        r = self.pin_list.currentRow()
        if r >= 0:
            self.pin_list.takeItem(r)
            del self.pinned[r]
            self.schedule()

    def clear_pins(self):
        self.pinned.clear()
        self.pin_list.clear()
        self.schedule()

    def save_figure(self):
        p, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save figure", "fd_curve.png", "PNG (*.png);;PDF (*.pdf);;SVG (*.svg)")
        if p:
            self.fig.savefig(p, dpi=300)

    def export_csv(self):
        if self.fd is None:
            return
        name = Path(self.item.path).stem + ".csv"
        p, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Export CSV", name, "CSV (*.csv)")
        if not p:
            return
        fd = self.fd
        F = self.corrected_force(fd)
        fcol = fd.force_key.split("/")[-1].replace(" ", "_")
        dcol = fd.distance_key.split("/")[-1].replace(" ", "_")
        suffix = "_offset_subtracted" if self.offset.isChecked() else ""
        hdr = f"time_s,{dcol}_um,{fcol}_pN{suffix}"
        np.savetxt(p, np.column_stack([fd.time_s, fd.distance_um, F]), delimiter=",",
                   header=hdr, comments="")

    def show_calibration(self):
        if not self.item:
            return
        cal = kymo_io.calibration(self.item.path)
        lines = []
        for ch, vals in cal.items():
            lines.append(f"== {ch}")
            lines += [f"  {k}: {v:.6g}" if isinstance(v, float) else f"  {k}: {v}" for k, v in vals.items()]
        show_text(self, "Force calibration", "\n".join(lines) or "No calibration in this file.")
