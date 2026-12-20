"""Confocal scan tab: 2D scan image(s) with contrast controls and an intensity profile."""

import numpy as np
import tifffile
from PyQt5 import QtCore, QtWidgets

import kymo_io
from kymo_panel import figure_area, scroll_panel
from widgets import VerticalButton
from widgets import ImageControls, add_controls, copy_button, info_button, show_text, with_info

PROFILE_COLOR = {"Red": "#ec4647", "Green": "#008a17", "Blue": "#257de0"}


class ScanPanel(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.item = None
        self.scan = None
        self._extent = None
        self._profile_lines = {}
        self._ax_img = self._ax_prof = None

        self._timer = QtCore.QTimer(self, singleShot=True, interval=25)
        self._timer.timeout.connect(self.redraw)

        self.fig, self.canvas, right = figure_area(self)

        panel = QtWidgets.QWidget()
        pl = QtWidgets.QVBoxLayout(panel)
        self.title_lbl = QtWidgets.QLabel("Select a scan in the list on the left.")
        self.title_lbl.setWordWrap(True)
        self.title_lbl.setStyleSheet("font-weight: bold")
        pl.addWidget(self.title_lbl)

        frame_row = QtWidgets.QHBoxLayout()
        self.frame = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.frame.setRange(0, 0)
        self.frame_box = QtWidgets.QSpinBox(minimum=1, maximum=1)
        self.frame_box.setKeyboardTracking(False)
        self.frame_box.setToolTip("Type a frame number and press Enter")
        self.frame_box.valueChanged.connect(lambda v: self.frame.setValue(v - 1))
        self.frame_lbl = QtWidgets.QLabel("/ 1")
        self.sum_frames = QtWidgets.QCheckBox("Sum all")
        self.frame.valueChanged.connect(self.reprocess)
        self.sum_frames.toggled.connect(self.reprocess)
        frame_row.addWidget(QtWidgets.QLabel("Frame"))
        frame_row.addWidget(self.frame, 1)
        frame_row.addWidget(self.frame_box)
        frame_row.addWidget(self.frame_lbl)
        frame_row.addWidget(self.sum_frames)
        frame_row.addWidget(info_button("frames"))
        pl.addLayout(frame_row)

        self.ctrl = ImageControls(self, tbin_label=None, pbin_label="Pixel binning (px)",
                                  pbin_key="scanbin", square_bin=True, bg_key="bg_scan",
                                  bg_items=["None", "Subtract per-column median",
                                            "Subtract per-row median"])
        self.ctrl.processing_changed.connect(self.reprocess)
        self.ctrl.display_changed.connect(self.schedule)
        form = add_controls(pl, self.ctrl)

        self.profile = QtWidgets.QCheckBox("Show profile of visible area")
        self.profile.setChecked(True)
        self.profile.toggled.connect(self.schedule)
        form.addRow("", with_info(self.profile, "profile"))

        row = QtWidgets.QHBoxLayout()
        b1 = QtWidgets.QPushButton("Save figure…")
        b1.clicked.connect(self.save_figure)
        b2 = QtWidgets.QPushButton("Export TIFF…")
        b2.clicked.connect(self.export_tiff)
        b3 = QtWidgets.QPushButton("File info")
        b3.clicked.connect(lambda: self.item and show_text(self, "File contents",
                                                            kymo_io.describe(self.item.path)))
        for b in (b1, b2, b3):
            row.addWidget(b)
        pl.addWidget(copy_button(self.fig))
        row.addWidget(info_button("export_scan"))
        pl.addLayout(row)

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
        self.scan = kymo_io.load_scan(item.path, item.name)
        self.item = item
        s = self.scan
        self.title_lbl.setText(s.name)
        self.frame.blockSignals(True)
        self.frame.setRange(0, s.num_frames - 1)
        self.frame.setValue(0)
        self.frame.blockSignals(False)
        self.frame.setEnabled(s.num_frames > 1)
        self.frame_box.blockSignals(True)
        self.frame_box.setRange(1, s.num_frames)
        self.frame_box.setValue(1)
        self.frame_box.blockSignals(False)
        self.frame_box.setEnabled(s.num_frames > 1)
        self.sum_frames.setEnabled(s.num_frames > 1)
        ny, nx = s.shape
        totals = ", ".join(f"{c}: {im.sum():,}" for c, im in s.images.items())
        c = s.center_um
        center = (f"Center x={c.get('x', 0):.2f}, y={c.get('y', 0):.2f}, z={c.get('z', 0):.2f} µm\n"
                  if c else "")
        self.info_lbl.setText(
            f"{nx} × {ny} px ({s.axes[0]} × {s.axes[1]}), {s.num_frames} frame(s)\n"
            f"Pixel size {s.pixel_size_um[0] * 1000:.0f} × {s.pixel_size_um[1] * 1000:.0f} nm, "
            f"pixel dwell {s.pixel_time_s * 1e3:.3f} ms\n"
            f"Frame time {s.frame_time_s:.2f} s\n{center}"
            f"Total photons – {totals}")
        self.ctrl.set_available(s.images)
        self._extent = None
        self.reprocess(auto=True)

    def frame_images(self):
        s = self.scan
        if self.sum_frames.isChecked():
            self.frame_lbl.setText(f"/ {s.num_frames} (all summed)")
            return {c: a.sum(axis=0) for c, a in s.images.items()}
        i = self.frame.value()
        self.frame_lbl.setText(f"/ {s.num_frames}")
        self.frame_box.blockSignals(True)
        self.frame_box.setValue(i + 1)
        self.frame_box.blockSignals(False)
        return {c: a[i] for c, a in s.images.items()}

    def reprocess(self, *_, auto=False):
        if self.scan:
            self.ctrl.process(self.frame_images(), auto=auto)
            self.schedule()

    def schedule(self, *_):
        self._timer.start()

    # ---------- drawing
    def redraw(self):
        processed = self.ctrl.processed
        if not processed:
            return
        s = self.scan
        img, cmap = self.ctrl.current_image()
        if img is None:
            return
        b = self.ctrl.pbin.value()
        ny, nx = next(iter(processed.values())).shape
        extent = (0, nx * b * s.pixel_size_um[0], ny * b * s.pixel_size_um[1], 0)

        prev = None
        if self._ax_img is not None:
            prev = (self._ax_img.get_xlim(), self._ax_img.get_ylim(), self._extent)

        self.fig.clear()
        self._profile_lines = {}
        if self.profile.isChecked():
            ax, axp = self.fig.subplots(2, 1, sharex=True, height_ratios=[2, 1])
        else:
            ax, axp = self.fig.subplots(1, 1), None
        ax.imshow(img, cmap=cmap, vmin=0, vmax=1, aspect="equal",
                  interpolation="nearest", extent=extent)
        ax.set_ylabel(f"{s.axes[1]} (µm)")
        title = s.name if s.num_frames == 1 else (
            f"{s.name} — " + ("sum of all frames" if self.sum_frames.isChecked()
                              else f"frame {self.frame.value() + 1}"))
        ax.set_title(title)
        self._ax_img, self._ax_prof = ax, axp
        if axp is None:
            ax.set_xlabel(f"{s.axes[0]} (µm)")
        else:
            axp.set_xlabel(f"{s.axes[0]} (µm)")
            axp.set_ylabel("Photons per column")
            axp.grid(alpha=0.25)
            x = (np.arange(nx) + 0.5) * b * s.pixel_size_um[0]
            for ch in processed:
                if self.ctrl.ch_ctrl[ch].isChecked():
                    (ln,) = axp.plot(x, np.zeros(nx), lw=1.5, color=PROFILE_COLOR[ch], label=ch)
                    self._profile_lines[ch] = ln
            if len(self._profile_lines) > 1:
                axp.legend(loc="upper right", fontsize=8, frameon=False)
            ax.callbacks.connect("ylim_changed", lambda _ax: self.update_profile())
        if prev and prev[2] == extent:
            ax.set_xlim(prev[0])
            ax.set_ylim(prev[1])
        self._extent = extent
        self.update_profile()
        self.canvas.draw_idle()

    def update_profile(self):
        """Sum the processed image over the rows that are currently visible."""
        if self._ax_prof is None or not self._profile_lines:
            return
        processed = self.ctrl.processed
        s = self.scan
        b = self.ctrl.pbin.value()
        ny = next(iter(processed.values())).shape[0]
        dy = b * s.pixel_size_um[1]
        y0, y1 = sorted(self._ax_img.get_ylim())
        r0 = int(np.clip(np.floor(y0 / dy), 0, ny - 1))
        r1 = int(np.clip(np.ceil(y1 / dy), r0 + 1, ny))
        top = 0
        for ch, ln in self._profile_lines.items():
            prof = processed[ch][r0:r1].sum(axis=0)
            ln.set_ydata(prof)
            top = max(top, float(prof.max()))
        lo = min(0, min(float(ln.get_ydata().min()) for ln in self._profile_lines.values()))
        self._ax_prof.set_ylim(lo, top * 1.05 if top > 0 else 1)
        self._ax_prof.set_title(f"rows {y0:.1f}–{y1:.1f} µm", fontsize=8, loc="right")
        self.canvas.draw_idle()

    # ---------- export
    def save_figure(self):
        p, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save figure", "scan.png", "PNG (*.png);;PDF (*.pdf);;SVG (*.svg);;TIFF (*.tif)")
        if p:
            self.fig.savefig(p, dpi=300)

    def export_tiff(self):
        processed = self.ctrl.processed
        if not processed:
            return
        p, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Export TIFF", "scan.tif", "TIFF (*.tif)")
        if not p:
            return
        chans = list(processed)
        stack = np.stack([processed[c] for c in chans]).astype(np.float32)
        tifffile.imwrite(p, stack, imagej=True, metadata={"axes": "CYX", "Labels": chans})
