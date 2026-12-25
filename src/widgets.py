"""Widgets and image helpers shared by the kymograph and scan panels."""

import io

import numpy as np
from PyQt5 import QtCore, QtGui, QtWidgets
from scipy.ndimage import gaussian_filter

from help_text import HELP

COLORMAPS = ["gray", "magma", "inferno", "afmhot", "hot", "viridis", "cividis",
             "Greens_r", "Reds_r", "Blues_r", "Greys"]
CH_COLOR = {"Red": (1, 0, 0), "Green": (0, 1, 0), "Blue": (0.2, 0.5, 1)}
SLIDER_STEPS = 1000

_help_dialog = None


def show_help(key, parent=None):
    """Show the explanation for one control in a shared, non-modal window."""
    global _help_dialog
    if _help_dialog is None:
        _help_dialog = QtWidgets.QDialog(parent)
        _help_dialog.resize(660, 680)
        _help_dialog.browser = QtWidgets.QTextBrowser()
        QtWidgets.QVBoxLayout(_help_dialog).addWidget(_help_dialog.browser)
    title, html = HELP[key]
    _help_dialog.setWindowTitle(title)
    _help_dialog.browser.setHtml(f"<h3>{title}</h3>" + html)
    _help_dialog.show()
    _help_dialog.raise_()


def info_button(key, parent=None):
    b = QtWidgets.QToolButton(parent)
    b.setText("ⓘ")
    b.setAutoRaise(True)
    b.setToolTip(f"How “{HELP[key][0]}” changes the data")
    b.clicked.connect(lambda: show_help(key, b.window()))
    return b


def with_info(widget, key):
    w = QtWidgets.QWidget()
    lay = QtWidgets.QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(widget, 1)
    lay.addWidget(info_button(key))
    return w


COPY_DPI = 300


def copy_figure(fig, dpi=COPY_DPI):
    """Put the figure, exactly as shown, on the clipboard as a PNG image."""
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=dpi)
    img = QtGui.QImage.fromData(buf.getvalue(), "PNG")   # keeps the dpi, so it pastes at figure size
    QtWidgets.QApplication.clipboard().setImage(img)


def copy_button(fig):
    """“Copy figure” button with its (i): copies the figure for pasting into PowerPoint etc."""
    b = QtWidgets.QPushButton("Copy figure")
    b.setToolTip("Copy the figure to the clipboard, ready to paste into PowerPoint, Keynote, Word …")

    def do_copy():
        copy_figure(fig)
        b.setText("Copied ✓")
        QtCore.QTimer.singleShot(1500, lambda: b.setText("Copy figure"))

    b.clicked.connect(do_copy)
    return with_info(b, "copy")


def show_text(parent, title, text):
    dlg = QtWidgets.QDialog(parent)
    dlg.setWindowTitle(title)
    dlg.resize(800, 600)
    txt = QtWidgets.QPlainTextEdit(text)
    txt.setReadOnly(True)
    QtWidgets.QVBoxLayout(dlg).addWidget(txt)
    dlg.show()


def value_box(lo, hi, decimals, step, width=78):
    """Number box that applies its value on Enter / leaving the box (not on every keystroke)."""
    b = QtWidgets.QDoubleSpinBox(minimum=lo, maximum=hi, decimals=decimals, singleStep=step)
    b.setKeyboardTracking(False)
    b.setMinimumWidth(width)
    b.setAlignment(QtCore.Qt.AlignRight)
    return b


class ChannelControls(QtWidgets.QGroupBox):
    """Min / Max / Gamma for one channel: drag the slider or type the value in the box.

    The exact values are stored here; the sliders only show them (1000 steps over the data range),
    so a typed value is used exactly.
    """
    changed = QtCore.pyqtSignal()

    def __init__(self, name):
        super().__init__(name)
        self.name = name
        self.vmax_data = 1.0
        self._lo, self._hi, self._gamma = 0.0, 1.0, 1.0
        self.setCheckable(True)
        self.setChecked(True)
        self.toggled.connect(self.changed)

        lay = QtWidgets.QGridLayout(self)
        lay.setColumnStretch(1, 1)
        self.low = self._slider(0, 0, SLIDER_STEPS)
        self.high = self._slider(SLIDER_STEPS, 0, SLIDER_STEPS)
        self.gamma = self._slider(100, 10, 300)
        self.low_box = value_box(-1e9, 1e9, 2, 1)
        self.high_box = value_box(-1e9, 1e9, 2, 1)
        self.gamma_box = value_box(0.05, 10, 2, 0.05)
        self.low_box.setToolTip("Type a value and press Enter")
        self.high_box.setToolTip("Type a value and press Enter")
        self.gamma_box.setToolTip("Type a value and press Enter")
        self.low_box.valueChanged.connect(lambda v: self._typed("lo", v))
        self.high_box.valueChanged.connect(lambda v: self._typed("hi", v))
        self.gamma_box.valueChanged.connect(lambda v: self._typed("gamma", v))
        for row, (txt, sl, box, key) in enumerate([("Min", self.low, self.low_box, "min"),
                                                   ("Max", self.high, self.high_box, "max"),
                                                   ("Gamma", self.gamma, self.gamma_box, "gamma")]):
            lay.addWidget(QtWidgets.QLabel(txt), row, 0)
            lay.addWidget(sl, row, 1)
            lay.addWidget(box, row, 2)
            lay.addWidget(info_button(key), row, 3)
        auto = QtWidgets.QPushButton("Auto")
        auto.setToolTip("Set min/max to the 0.5 / 99.8 percentile of the image")
        auto.clicked.connect(self.request_auto)
        lay.addWidget(auto, 3, 1, 1, 2)
        lay.addWidget(info_button("auto"), 3, 3)
        on_off = info_button("channel")
        on_off.setText("ⓘ on/off")
        lay.addWidget(on_off, 3, 0)
        self._auto_cb = None
        self._sync()

    def _slider(self, val, lo, hi):
        s = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        s.setMinimumWidth(50)
        s.setRange(lo, hi)
        s.setValue(val)
        s.valueChanged.connect(self._dragged)
        return s

    def _dragged(self):
        f = self.vmax_data / SLIDER_STEPS
        src = self.sender()
        if src is self.low:
            self._lo = min(self.low.value() * f, self._hi - 1e-9)
        elif src is self.high:
            self._hi = max(self.high.value() * f, self._lo + 1e-9)
        elif src is self.gamma:
            self._gamma = self.gamma.value() / 100.0
        self._sync(skip=src)
        self.changed.emit()

    def _typed(self, which, v):
        if which == "lo":
            self._lo = v
            if self._hi <= v:
                self._hi = v + max(abs(v) * 1e-3, 1e-6)
        elif which == "hi":
            self._hi = v
            if self._lo >= v:
                self._lo = v - max(abs(v) * 1e-3, 1e-6)
        else:
            self._gamma = v
        self._sync()
        self.changed.emit()

    def _sync(self, skip=None):
        """Show the stored values on the sliders and boxes without triggering them."""
        f = SLIDER_STEPS / max(self.vmax_data, 1e-12)
        dec = 0 if self.vmax_data >= 1000 else (1 if self.vmax_data >= 100 else (2 if self.vmax_data >= 1 else 4))
        for w, v in ((self.low, self._lo * f), (self.high, self._hi * f), (self.gamma, self._gamma * 100)):
            if w is not skip:
                w.blockSignals(True)
                w.setValue(int(round(np.clip(v, w.minimum(), w.maximum()))))
                w.blockSignals(False)
        for b, v in ((self.low_box, self._lo), (self.high_box, self._hi), (self.gamma_box, self._gamma)):
            b.blockSignals(True)
            if b is not self.gamma_box:
                b.setDecimals(dec)
                b.setSingleStep(max(self.vmax_data / 100, 10 ** -dec))
            b.setValue(v)
            b.blockSignals(False)

    def limits(self):
        return self._lo, self._hi

    def gamma_value(self):
        return self._gamma

    def set_limits(self, lo, hi):
        self._lo, self._hi = float(lo), float(max(hi, lo + 1e-9))
        self._sync()

    def request_auto(self):
        if self._auto_cb:
            self._auto_cb(self)

    def normalize(self, img):
        lo, hi = self.limits()
        out = np.clip((img - lo) / max(hi - lo, 1e-12), 0, 1)
        return out ** (1.0 / self.gamma_value())


class ImageControls(QtCore.QObject):
    """Display mode, colormap, processing and per-channel contrast for a multi-channel image.

    The owner adds `form_rows` to a QFormLayout and `channel_boxes` to its layout,
    and connects `processing_changed` / `display_changed`.
    """
    processing_changed = QtCore.pyqtSignal()
    display_changed = QtCore.pyqtSignal()

    def __init__(self, parent, tbin_label="Time binning (lines)", tbin_key="tbin",
                 pbin_label="Position binning (px)", bg_items=None, bg_key="bg",
                 pbin_key="pbin", square_bin=False):
        super().__init__(parent)
        self.processed = {}
        self.only = None       # show just these channels, as RGB, for now (not a setting: never saved)
        self.square_bin = square_bin
        self.mode = QtWidgets.QComboBox()
        self.mode.addItems(["RGB composite", "Red", "Green", "Blue", "Sum of channels"])
        self.cmap = QtWidgets.QComboBox()
        self.cmap.addItems(COLORMAPS)
        self.invert = QtWidgets.QCheckBox("Invert colormap")
        for w in (self.mode, self.cmap):
            w.currentIndexChanged.connect(self.display_changed)
        self.invert.toggled.connect(self.display_changed)

        self.tbin = QtWidgets.QSpinBox(minimum=1, maximum=200, value=1)
        self.pbin = QtWidgets.QSpinBox(minimum=1, maximum=20, value=1)
        self.sigma = QtWidgets.QDoubleSpinBox(minimum=0, maximum=10, singleStep=0.25, value=0)
        self.bg = QtWidgets.QComboBox()
        self.bg.addItems(bg_items or ["None", "Subtract per-line median", "Subtract per-position median"])
        for w in (self.tbin, self.pbin, self.sigma):
            w.valueChanged.connect(self.processing_changed)
        self.bg.currentIndexChanged.connect(self.processing_changed)

        self.form_rows = [("Display", with_info(self.mode, "display")),
                          ("Colormap", with_info(self.cmap, "cmap")),
                          ("", with_info(self.invert, "invert"))]
        if tbin_label:
            self.form_rows.append((tbin_label, with_info(self.tbin, tbin_key)))
        self.form_rows += [(pbin_label, with_info(self.pbin, pbin_key)),
                           ("Gaussian blur σ (px)", with_info(self.sigma, "sigma")),
                           ("Background", with_info(self.bg, bg_key))]

        self.ch_ctrl = {}
        self.channel_boxes = []
        for ch in CH_COLOR:
            c = ChannelControls(ch)
            c.changed.connect(self.display_changed)
            c._auto_cb = self.auto_channel
            self.ch_ctrl[ch] = c
            self.channel_boxes.append(c)
        self.auto_all_btn = QtWidgets.QPushButton("Auto contrast all")
        self.auto_all_btn.clicked.connect(self.auto_all)

    def set_available(self, channels):
        for ch, c in self.ch_ctrl.items():
            c.setEnabled(ch in channels)

    def process(self, images, auto=False):
        """images: channel -> 2D array (rows, cols). Binning: rows by pbin, cols by tbin."""
        tb, pb, sigma = self.tbin.value(), self.pbin.value(), self.sigma.value()
        if self.square_bin:
            tb = pb
        bg = self.bg.currentIndex()
        self.processed = {}
        for ch, im in images.items():
            a = im.astype(np.float64)
            nr, nc = (a.shape[0] // pb) * pb, (a.shape[1] // tb) * tb
            a = a[:nr, :nc].reshape(nr // pb, pb, nc // tb, tb).sum(axis=(1, 3))
            if sigma > 0:
                a = gaussian_filter(a, sigma)
            if bg == 1:
                a = a - np.median(a, axis=0, keepdims=True)
            elif bg == 2:
                a = a - np.median(a, axis=1, keepdims=True)
            self.processed[ch] = a
        for ch, c in self.ch_ctrl.items():
            if ch in self.processed:
                old_lo, old_hi = c.limits()
                old_max = c.vmax_data
                c.vmax_data = max(float(self.processed[ch].max()), 1e-9)
                if auto:
                    self.auto_channel(c, redraw=False)
                else:
                    # keep the same relative contrast when the data range changes
                    s = c.vmax_data / old_max if old_max else 1
                    c.set_limits(old_lo * s, old_hi * s)
        return self.processed

    def auto_channel(self, c, redraw=True):
        a = self.processed.get(c.name)
        if a is None:
            return
        lo, hi = np.percentile(a, [0.5, 99.8])
        c.set_limits(max(lo, 0), hi if hi > lo else lo + 1)
        if redraw:
            self.display_changed.emit()

    def auto_all(self):
        for c in self.ch_ctrl.values():
            self.auto_channel(c, redraw=False)
        self.display_changed.emit()

    def cmap_name(self):
        n = self.cmap.currentText()
        if self.invert.isChecked():
            n = n[:-2] if n.endswith("_r") else n + "_r"
        return n

    def settings(self):
        """The display state as plain values (saved with the tracks so the picture can be redrawn)."""
        d = {"display": self.mode.currentText(), "colormap": self.cmap_name(),
             "time_binning": self.tbin.value() if not self.square_bin else self.pbin.value(),
             "position_binning": self.pbin.value(), "blur_sigma_px": self.sigma.value(),
             "background": self.bg.currentText()}
        for ch, c in self.ch_ctrl.items():
            if ch in self.processed:
                lo, hi = c.limits()
                d[ch] = {"on": bool(c.isChecked()), "min": lo, "max": hi, "gamma": c.gamma_value()}
        return d

    def apply_settings(self, d):
        """Set the controls from settings() without signals (contrast: call apply_limits after process)."""
        widgets = [self.mode, self.cmap, self.invert, self.tbin, self.pbin, self.sigma, self.bg]
        for w in widgets:
            w.blockSignals(True)
        try:
            if self.mode.findText(d["display"]) >= 0:
                self.mode.setCurrentText(d["display"])
            name = d["colormap"]
            if name in COLORMAPS:
                self.cmap.setCurrentText(name)
                self.invert.setChecked(False)
            elif name + "_r" in COLORMAPS:
                self.cmap.setCurrentText(name + "_r")
                self.invert.setChecked(True)
            elif name.endswith("_r") and name[:-2] in COLORMAPS:
                self.cmap.setCurrentText(name[:-2])
                self.invert.setChecked(True)
            self.tbin.setValue(int(d["time_binning"]))
            self.pbin.setValue(int(d["position_binning"]))
            self.sigma.setValue(float(d["blur_sigma_px"]))
            if self.bg.findText(d["background"]) >= 0:
                self.bg.setCurrentText(d["background"])
        finally:
            for w in widgets:
                w.blockSignals(False)

    def apply_limits(self, d):
        for ch, c in self.ch_ctrl.items():
            if ch in d and ch in self.processed:
                c.blockSignals(True)
                c.setChecked(d[ch]["on"])
                c.blockSignals(False)
                c._gamma = float(d[ch]["gamma"])
                c.set_limits(d[ch]["min"], d[ch]["max"])

    def shows(self, channels):
        """True if the user's display is an RGB composite with these channels switched on."""
        return (self.mode.currentText() == "RGB composite"
                and all(self.ch_ctrl[c].isChecked() for c in channels))

    def current_image(self):
        """(image, cmap): RGB array with cmap None, or 0…1 array with a colormap name."""
        if not self.processed:
            return None, None
        mode = self.mode.currentText()
        if mode == "RGB composite" or self.only:
            shape = next(iter(self.processed.values())).shape
            rgb = np.zeros(shape + (3,))
            for ch, a in self.processed.items():
                c = self.ch_ctrl[ch]
                if (ch in self.only) if self.only else c.isChecked():
                    rgb += c.normalize(a)[..., None] * np.array(CH_COLOR[ch])
            return np.clip(rgb, 0, 1), None
        if mode == "Sum of channels":
            a = sum(a for ch, a in self.processed.items() if self.ch_ctrl[ch].isChecked())
            if np.isscalar(a):
                return None, None
            lo, hi = np.percentile(a, [0.5, 99.8])
            return np.clip((a - lo) / max(hi - lo, 1e-12), 0, 1), self.cmap_name()
        if mode not in self.processed:
            return None, None
        return self.ch_ctrl[mode].normalize(self.processed[mode]), self.cmap_name()


def add_controls(layout, ctrl):
    """Put an ImageControls' widgets into a QVBoxLayout. Returns the QFormLayout."""
    form = QtWidgets.QFormLayout()
    for label, w in ctrl.form_rows:
        form.addRow(label, w)
    layout.addLayout(form)
    for b in ctrl.channel_boxes:
        layout.addWidget(b)
    layout.addWidget(with_info(ctrl.auto_all_btn, "auto"))
    return form


class VerticalButton(QtWidgets.QPushButton):
    """A narrow blue strip with an arrow and rotated text, used to bring back a hidden panel."""

    def __init__(self, text, parent=None):
        super().__init__(parent)
        self._text = text
        self.setFixedWidth(26)
        self.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Expanding)
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setStyleSheet("QPushButton { background: #1d5fb0; border: none; border-right: 1px solid #164a8a; }"
                           "QPushButton:hover { background: #2a73cf; }")

    def sizeHint(self):
        return QtCore.QSize(26, self.fontMetrics().horizontalAdvance(self._text) + 50)

    def minimumSizeHint(self):
        return self.sizeHint()

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setPen(QtGui.QColor("white"))
        f = p.font()
        f.setBold(True)
        p.setFont(f)
        fm = QtGui.QFontMetrics(f)
        p.drawText(QtCore.QRectF(0, 8, self.width(), 18), QtCore.Qt.AlignCenter, "▶")
        p.translate(self.width() / 2, 34)
        p.rotate(90)
        p.drawText(QtCore.QPointF(0, (fm.ascent() - fm.descent()) / 2), self._text)
        p.end()
