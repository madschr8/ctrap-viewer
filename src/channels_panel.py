"""Channels tab: the ticked channels of the open file stacked on one time axis, optionally with
the kymograph on top (as processed in the Kymograph tab).

Navigation (all plots share the time axis):
  scroll up/down            zoom in/out in time around the mouse
  horizontal / shift+scroll pan along time
  scrollbar, ◀ ▶, window    pan and set the visible window length
A cursor line through all plots shows the value of every channel at that time.
When zoomed in, the channels are reloaded at full resolution for the visible window.
"""

import numpy as np
from PyQt5 import QtCore, QtWidgets

import kymo_io
from kymo_panel import figure_area
from overview import TYPE_COLOR
from overview import FlowLayout
from widgets import VerticalButton, copy_button, info_button, value_box

LINE = "#257de0"
PHOTON_COLOR = {"Red": "#ec4647", "Green": "#008a17", "Blue": "#257de0"}

# one-line y labels for channels whose "group\nname" label is too long: on short plots the
# two-line labels run into each other
SHORT_LABEL = {
    "Diagnostics/Microstage position X": "Stage X",
    "Diagnostics/Microstage position Y": "Stage Y",
    "Confocal diagnostics/Excitation Laser Red": "Red laser",
    "Confocal diagnostics/Excitation Laser Green": "Green laser",
    "Confocal diagnostics/Excitation Laser Blue": "Blue laser",
}


def y_label(key, unit):
    group, name = key.split("/", 1)
    text = SHORT_LABEL.get(key, f"{group}\n{name}")
    return text + (f" ({unit})" if unit else "")
CURSOR = "#191919"
SCROLL_STEPS = 10000


class ChannelsPanel(QtWidgets.QWidget):
    kymo_toggled = QtCore.pyqtSignal()
    def __init__(self, kymo_panel=None, parent=None):
        super().__init__(parent)
        self.kymo_panel = kymo_panel
        self.summary = None
        self.keys = []
        self._cache = {}
        self._dirty = False
        self.lines = {}            # key -> (ax, Line2D, unit, scale)
        self.kymo_ax = None
        self.kymo_im = None
        self.axes = []
        self._t_full = (0.0, 1.0)  # seconds since file start
        self._bg = None
        self._cursor_lines = []
        self._updating_scroll = False

        # left: holder for the Kymograph tab's settings (moved here by the main window)
        self.settings_holder = QtWidgets.QWidget()
        hl = QtWidgets.QVBoxLayout(self.settings_holder)
        hl.setContentsMargins(0, 0, 0, 0)
        self.settings_holder.hide()
        right = QtWidgets.QWidget()
        self.split = QtWidgets.QSplitter()
        self.split.addWidget(self.settings_holder)
        self.split.addWidget(right)
        self.split.setStretchFactor(1, 1)
        self.settings_strip = VerticalButton("Show settings")
        self.settings_strip.setToolTip("Show the kymograph settings (Ctrl/⌘+2)")
        self.settings_strip.hide()
        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self.settings_strip)
        outer.addWidget(self.split, 1)

        lay = QtWidgets.QVBoxLayout(right)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)

        top_w = QtWidgets.QWidget()
        top = self.top_flow = FlowLayout(top_w, spacing=6)   # wraps instead of forcing the window wider
        top.setContentsMargins(6, 4, 6, 0)

        def group(*widgets):
            g = QtWidgets.QWidget()
            h = QtWidgets.QHBoxLayout(g)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(4)
            for x in widgets:
                h.addWidget(x)
            return g

        self.range = QtWidgets.QComboBox()
        self.range.setMinimumWidth(200)
        self.range.setMaximumWidth(380)
        self.range.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.range.setMinimumContentsLength(24)
        self.range.currentIndexChanged.connect(lambda _: self.redraw())
        top.addWidget(group(QtWidgets.QLabel("Time range"), self.range))
        self.show_kymo = QtWidgets.QCheckBox("Kymograph on top")
        self.show_kymo.setToolTip("Show the kymograph with the settings of the Kymograph tab")
        self.show_kymo.setChecked(True)
        self.show_kymo.toggled.connect(lambda _: self.redraw(keep_view=True))
        self.show_kymo.toggled.connect(lambda _: self.kymo_toggled.emit())
        top.addWidget(self.show_kymo)
        self.shade = QtWidgets.QCheckBox("Shade measurements")
        self.shade.setChecked(True)
        self.shade.toggled.connect(lambda _: self.redraw(keep_view=True))
        top.addWidget(self.shade)
        self.npts = QtWidgets.QComboBox()
        self.npts.addItems(["100", "250", "500", "1000", "2000", "4000", "10000", "40000"])
        self.npts.setCurrentText("4000")
        self.npts.setToolTip("Maximum points per channel in the visible window.\n"
                             "Few points = block averages = the general trend.")
        self.npts.currentIndexChanged.connect(lambda _: self.redraw(keep_view=True))
        top.addWidget(group(QtWidgets.QLabel("Points"), self.npts))
        self.heights_btn = QtWidgets.QToolButton(text="Plot order && heights ▾")
        self.heights_btn.setToolTip("Change the order of the plots and how much vertical space each gets")
        self.heights_btn.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self.heights_menu = QtWidgets.QMenu(self)
        self.heights_menu.aboutToShow.connect(self._build_heights_menu)
        self.heights_btn.setMenu(self.heights_menu)
        top.addWidget(self.heights_btn)
        top.addWidget(info_button("channels"))
        save = QtWidgets.QPushButton("Save figure…")
        save.clicked.connect(self.save_figure)
        top.addWidget(save)
        lay.addWidget(top_w)

        self.fig, self.canvas, area = figure_area(self)
        top.addWidget(copy_button(self.fig))
        lay.addWidget(area, 1)

        nav = QtWidgets.QHBoxLayout()
        nav.setContentsMargins(6, 0, 6, 2)
        self.left_btn = QtWidgets.QToolButton(text="◀")
        self.right_btn = QtWidgets.QToolButton(text="▶")
        self.left_btn.setToolTip("Move back by half a window")
        self.right_btn.setToolTip("Move forward by half a window")
        self.left_btn.clicked.connect(lambda: self.pan(-0.5))
        self.right_btn.clicked.connect(lambda: self.pan(0.5))
        self.scroll = QtWidgets.QScrollBar(QtCore.Qt.Horizontal)
        self.scroll.setMinimumWidth(80)
        self.scroll.setRange(0, 0)
        self.scroll.valueChanged.connect(self._on_scroll)
        self.window = QtWidgets.QDoubleSpinBox(minimum=0.01, maximum=1e6, decimals=2, singleStep=1)
        self.window.setSuffix(" s")
        self.window.setToolTip("Length of the visible time window")
        self.window.editingFinished.connect(lambda: self.set_window(self.window.value()))
        all_btn = QtWidgets.QPushButton("Show all")
        all_btn.clicked.connect(self.show_all)
        self.drag_zoom = QtWidgets.QCheckBox("Drag to zoom time")
        self.drag_zoom.setChecked(True)
        self.drag_zoom.setToolTip("Drag left/right in any plot to zoom into that time window.\n"
                                  "Double-click to go back to the previous window.")
        self.top_flow.addWidget(self.drag_zoom)
        nav.addWidget(self.left_btn)
        nav.addWidget(self.scroll, 1)
        nav.addWidget(self.right_btn)
        nav.addWidget(QtWidgets.QLabel("Window"))
        nav.addWidget(self.window)
        nav.addWidget(all_btn)
        nav.addWidget(info_button("navigate"))
        lay.addLayout(nav)

        self.readout = QtWidgets.QLabel(" ")
        self.readout.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.readout.setStyleSheet("padding: 2px 8px; font-family: Menlo, monospace; color: #333")
        # a long readout is cut off rather than making the window wider
        self.readout.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
        lay.addWidget(self.readout)

        self._reload_timer = QtCore.QTimer(self, singleShot=True, interval=250)
        self._reload_timer.timeout.connect(self.reload_visible)
        self.canvas.installEventFilter(self)
        self.canvas.mpl_connect("motion_notify_event", self._on_motion)
        self.canvas.mpl_connect("button_press_event", self._on_press)
        self.canvas.mpl_connect("button_release_event", self._on_release)
        self.toolbar = self.canvas.nav_toolbar
        self.heights = {}          # plot key ("kymo" or channel key) -> relative height
        self.order = ["kymo"]      # plot keys in the order they are drawn (top to bottom)
        self._drag = None          # (x0 data, x0 pixel) while dragging a time window
        self._span_rects = []
        self.canvas.mpl_connect("draw_event", self._on_draw)
        self.canvas.mpl_connect("axes_leave_event", lambda e: self._hide_cursor())
        self.hint = "Tick channels in the list on the left to plot them against time."

        if kymo_panel is not None:
            kymo_panel.rendered.connect(self.update_kymo_image)

    # ---------- inputs
    def set_file(self, summary):
        self.summary = summary
        self._cache = {}
        self.range.blockSignals(True)
        self.range.clear()
        self.range.addItem(f"Whole file ({summary.duration_s:.1f} s)", (summary.start_ns, summary.stop_ns))
        for it in summary.items:
            self.range.addItem(f"{it.group}: {it.name} ({it.duration_s:.1f} s)", (it.start_ns, it.stop_ns))
        self.range.blockSignals(False)
        self._dirty = True
        self._fresh = True         # new file: do not carry over the previous zoom

    def set_channels(self, keys):
        self.keys = keys
        self._dirty = True
        if self.isVisible():
            self.redraw(keep_view=True)

    def showEvent(self, e):
        super().showEvent(e)
        if self._dirty:
            QtCore.QTimer.singleShot(0, lambda: self.redraw(keep_view=True))

    def kymo_data(self):
        """The Kymograph tab's current image if it belongs to the open file."""
        kp = self.kymo_panel
        if kp is None or self.summary is None or kp.item is None or kp.item.path != self.summary.path:
            return None
        return kp.overlay_image()

    # ---------- data
    def _load(self, key, t0, t1, n):
        # round the window so small pans reuse the cache
        span = max(t1 - t0, 1)
        q = span / 50
        t0q, t1q = int(np.floor(t0 / q) * q), int(np.ceil(t1 / q) * q)
        ck = (key, t0q, t1q, n)
        if ck not in self._cache:
            if len(self._cache) > 200:
                self._cache.clear()
            self._cache[ck] = kymo_io.load_channel(self.summary.path, key, t0q, t1q, n)
        return self._cache[ck]

    # ---------- drawing
    def redraw(self, *_, keep_view=False):
        prev = self.xlim() if (keep_view and self.axes and not getattr(self, "_fresh", False)) else None
        self._fresh = False
        self._dirty = False
        self.fig.clear()
        self.toolbar.update()      # forget the zoom history of the old plots
        self.lines, self.axes, self.kymo_ax, self.kymo_im = {}, [], None, None
        self._cursor_lines, self._bg, self._span_rects = [], None, []
        self.plot_keys = []
        kymo = self.kymo_data() if self.show_kymo.isChecked() else None
        self.show_kymo.setEnabled(self.kymo_panel is not None and self.kymo_data() is not None)
        if not self.summary or (not self.keys and kymo is None):
            self.fig.text(0.5, 0.5, self.hint, ha="center", va="center", color="#666")
            self.canvas.draw_idle()
            return
        t0, t1 = self.range.currentData()
        origin = self.summary.start_ns
        self._t_full = ((t0 - origin) / 1e9, (t1 - origin) / 1e9)
        n_axes = len(self.keys) + (kymo is not None)
        self.plot_keys = self.ordered((["kymo"] if kymo is not None else []) + list(self.keys))
        ratios = [self.height_of(k) for k in self.plot_keys]
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            axes = list(self.fig.subplots(n_axes, 1, sharex=True, squeeze=False,
                                          height_ratios=ratios)[:, 0])
            self.axes = list(axes)          # all plots, top to bottom
            by_key = dict(zip(self.plot_keys, axes))
            if kymo is not None:
                self.kymo_ax = by_key["kymo"]
                self._draw_kymo(kymo)
            chans = {c.key: c for c in self.summary.channels}
            n = int(self.npts.currentText())
            for key in [k for k in self.plot_keys if k != "kymo"]:
                ax = by_key[key]
                ch = chans.get(key)
                t, v = self._load(key, t0, t1, n)
                photons = key.startswith("Photon count")
                scale, unit = (1e-3, "kHz") if photons else (1, ch.unit if ch else "")
                color = PHOTON_COLOR.get(key.split("/")[-1], LINE) if photons else LINE
                if kymo_io.is_step(key):    # a setting: holds its value until the next one
                    (ln,) = ax.plot((t - origin) / 1e9, v * scale, lw=1, color=color, drawstyle="steps-post")
                else:
                    (ln,) = ax.plot((t - origin) / 1e9, v * scale, lw=1, color=color,
                                    marker="." if len(v) < 300 else None, ms=3)
                ax.set_ylabel(y_label(key, unit), fontsize=8)
                ax.grid(alpha=0.25)
                ax.tick_params(labelsize=8)
                self.lines[key] = (ax, ln, unit, scale)
            if self.shade.isChecked():
                self._shade(origin, t0, t1)
            self.axes[-1].set_xlabel("Time since file start (s)")
            self.axes[-1].set_xlim(*self._t_full)
            if prev is not None and prev[0] >= self._t_full[0] - 1e-9 and prev[1] <= self._t_full[1] + 1e-9:
                self.axes[0].set_xlim(*prev)
            for ax in self.axes:
                cl = ax.axvline(self._t_full[0], color=CURSOR, lw=0.8, visible=False, animated=True)
                self._cursor_lines.append(cl)
                sp = ax.axvspan(self._t_full[0], self._t_full[0], color="#257de0", alpha=0.2,
                                visible=False, animated=True, lw=0)
                self._span_rects.append(sp)
            self.axes[0].callbacks.connect("xlim_changed", self._on_xlim)
        except Exception as e:
            self.fig.clear()
            self.axes = []
            self.fig.text(0.5, 0.5, f"Could not plot: {e}", ha="center", va="center", color="#ec4647")
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        self._sync_scroll()
        self.canvas.draw_idle()

    def _draw_kymo(self, kymo):
        img, cmap, t0_ns, dur_s, x_end, name = kymo
        a = (t0_ns - self.summary.start_ns) / 1e9
        ax = self.kymo_ax
        self.kymo_im = ax.imshow(img, cmap=cmap, vmin=0, vmax=1, aspect="auto", interpolation="nearest",
                                 extent=(a, a + dur_s, x_end, 0))
        ax.set_ylabel("Kymograph\nposition (µm)", fontsize=8)
        ax.tick_params(labelsize=8)
        ax.set_title(name, fontsize=9, loc="left")

    def update_kymo_image(self):
        """Kymograph tab settings changed: update the image in place (keeps the zoom)."""
        if self.kymo_im is None:
            if self.isVisible() and self.show_kymo.isChecked() and self.kymo_data() is not None:
                self.redraw()
            else:
                self._dirty = True
            return
        kymo = self.kymo_data()
        if kymo is None:
            self._dirty = True
            return
        img, cmap, t0_ns, dur_s, x_end, name = kymo
        a = (t0_ns - self.summary.start_ns) / 1e9
        xlim, ylim = self.kymo_ax.get_xlim(), self.kymo_ax.get_ylim()
        self.kymo_im.set_data(img)
        if cmap:
            self.kymo_im.set_cmap(cmap)
        self.kymo_im.set_extent((a, a + dur_s, x_end, 0))
        self.kymo_ax.set_title(name, fontsize=9, loc="left")
        self.kymo_ax.set_xlim(xlim)
        self.kymo_ax.set_ylim(ylim)
        self.canvas.draw_idle()

    def ordered(self, keys):
        """keys sorted by the user's plot order; new keys go below the known ones."""
        for k in keys:
            if k not in self.order:
                self.order.append(k)
        return sorted(keys, key=self.order.index)

    def move_plot(self, key, d):
        """Move a plot up (d = -1) or down (d = +1) among the plots that are shown."""
        cur = list(self.plot_keys)
        i = cur.index(key)
        j = i + d
        if not 0 <= j < len(cur):
            return
        a, b = self.order.index(cur[i]), self.order.index(cur[j])
        self.order[a], self.order[b] = self.order[b], self.order[a]
        self.redraw(keep_view=True)

    def _shade(self, origin, t0, t1):
        shown = [it for it in self.summary.items if not (it.stop_ns < t0 or it.start_ns > t1)]
        for i, it in enumerate(shown):
            a, b = (it.start_ns - origin) / 1e9, (it.stop_ns - origin) / 1e9
            col = TYPE_COLOR.get(it.group, "#999999")
            for ax, *_ in self.lines.values():
                ax.axvspan(a, b, color=col, alpha=0.08, lw=0)
            top = self.axes[0]
            # label above the top plot (unless that is the kymograph, which has a title)
            if top is not self.kymo_ax:
                top.annotate(f"{it.group}: {it.name}", (max(a, self._t_full[0]), 1),
                             xycoords=top.get_xaxis_transform(), xytext=(2, 2 + 10 * i),
                             textcoords="offset points", fontsize=7, color="#191919",
                             annotation_clip=True)

    # ---------- navigation
    def xlim(self):
        return self.axes[0].get_xlim() if self.axes else self._t_full

    def set_xlim(self, a, b):
        if not self.axes:
            return
        lo, hi = self._t_full
        w = min(b - a, hi - lo)
        w = max(w, 1e-3)
        a = min(max(a, lo), hi - w)
        self.axes[0].set_xlim(a, a + w)
        self.canvas.draw_idle()

    def pan(self, frac):
        a, b = self.xlim()
        d = (b - a) * frac
        self.set_xlim(a + d, b + d)

    def zoom(self, factor, center=None):
        a, b = self.xlim()
        c = (a + b) / 2 if center is None else center
        self.set_xlim(c - (c - a) * factor, c + (b - c) * factor)

    def set_window(self, w):
        a, b = self.xlim()
        c = (a + b) / 2
        self.set_xlim(c - w / 2, c + w / 2)

    def show_all(self):
        self.set_xlim(*self._t_full)

    def eventFilter(self, obj, ev):
        if obj is self.canvas and ev.type() == QtCore.QEvent.Wheel and self.axes:
            dx, dy = ev.angleDelta().x(), ev.angleDelta().y()
            shift = ev.modifiers() & (QtCore.Qt.ShiftModifier | QtCore.Qt.AltModifier)
            if abs(dx) > abs(dy) or shift:
                d = dx if abs(dx) > abs(dy) else dy
                self.pan(-d / 1200)
            elif dy:
                x, y = self.canvas.mouseEventCoords(ev.position())
                center = None
                for ax in self.axes:
                    if ax.bbox.contains(x, y):
                        center = ax.transData.inverted().transform((x, y))[0]
                        break
                self.zoom(0.9985 ** dy, center)
            return True
        return super().eventFilter(obj, ev)

    def _on_xlim(self, ax):
        self._sync_scroll()
        self._reload_timer.start()

    def _sync_scroll(self):
        lo, hi = self._t_full
        a, b = self.xlim()
        full = max(hi - lo, 1e-9)
        page = int(round((b - a) / full * SCROLL_STEPS))
        self._updating_scroll = True
        self.scroll.setRange(0, max(0, SCROLL_STEPS - page))
        self.scroll.setPageStep(max(page, 1))
        self.scroll.setSingleStep(max(page // 10, 1))
        self.scroll.setValue(int(round((a - lo) / full * SCROLL_STEPS)))
        self._updating_scroll = False
        self.window.blockSignals(True)
        self.window.setValue(b - a)
        self.window.blockSignals(False)

    def _on_scroll(self, v):
        if self._updating_scroll or not self.axes:
            return
        lo, hi = self._t_full
        a, b = self.xlim()
        start = lo + v / SCROLL_STEPS * (hi - lo)
        self.axes[0].set_xlim(start, start + (b - a))
        self.canvas.draw_idle()

    def reload_visible(self):
        """Reload the channels for the visible window (more detail when zoomed in)."""
        if not self.lines or not self.summary:
            return
        a, b = self.xlim()
        origin = self.summary.start_ns
        pad = (b - a) * 0.5
        t0 = origin + int((a - pad) * 1e9)
        t1 = origin + int((b + pad) * 1e9)
        n = int(self.npts.currentText()) * 2
        for key, (ax, ln, unit, scale) in self.lines.items():
            try:
                t, v = self._load(key, t0, t1, n)
            except Exception:
                continue
            ln.set_data((t - origin) / 1e9, v * scale)
            vis = ((t - origin) / 1e9 >= a) & ((t - origin) / 1e9 <= b)
            if vis.any():
                lo, hi = np.nanmin(v[vis] * scale), np.nanmax(v[vis] * scale)
                m = (hi - lo) * 0.08 or abs(hi) * 0.05 or 1
                ax.set_ylim(lo - m, hi + m)
        self.canvas.draw_idle()

    # ---------- cursor
    def _on_draw(self, _):
        self._bg = self.canvas.copy_from_bbox(self.fig.bbox)

    def _hide_cursor(self):
        if self._bg is not None:
            self.canvas.restore_region(self._bg)
            self.canvas.blit(self.fig.bbox)

    def _on_motion(self, e):
        if not self.axes or self._bg is None:
            return
        x = self._xdata(e)
        if x is None:
            return
        self.canvas.restore_region(self._bg)
        for ax, cl, sp in zip(self.axes, self._cursor_lines, self._span_rects):
            cl.set_xdata([x, x])
            cl.set_visible(True)
            ax.draw_artist(cl)
            if self._drag is not None:
                a, b = sorted((self._drag[0], x))
                sp.set_x(a)
                sp.set_width(b - a)
                sp.set_visible(True)
                ax.draw_artist(sp)
        self.canvas.blit(self.fig.bbox)
        if e.inaxes is None:
            return
        parts = [f"t = {x:9.3f} s"]
        if e.inaxes is self.kymo_ax and e.ydata is not None:
            parts.append(f"position = {e.ydata:6.2f} µm")
        names = [k.split("/")[-1] for k in self.lines]
        for key, (ax, ln, unit, scale) in self.lines.items():
            label = key.split("/")[-1]
            if names.count(label) > 1:
                label = key.replace("/", " ")
            xs, ys = ln.get_data()
            if len(xs) == 0 or x < xs[0] or x > xs[-1]:
                continue
            if kymo_io.is_step(key):        # the value in effect at x
                i = max(np.searchsorted(xs, x, side="right") - 1, 0)
            else:
                i = min(np.searchsorted(xs, x), len(xs) - 1)
            parts.append(f"{label} = {ys[i]:.4g} {unit}")
        self.readout.setText("   │   ".join(parts))

    def _xdata(self, e):
        """Time under the mouse, also when it is between or beside the plots (while dragging)."""
        if e.inaxes is not None and e.xdata is not None:
            return e.xdata
        if self._drag is None or not self.axes:
            return None
        return self.axes[0].transData.inverted().transform((e.x, e.y))[0]

    # ---------- drag along time to zoom
    def _on_press(self, e):
        if e.button != 1 or e.inaxes not in self.axes or self.toolbar.mode:
            return
        if e.dblclick:
            self.toolbar.back()     # previous window
            return
        if self.drag_zoom.isChecked():
            self._drag = (e.xdata, e.x)

    def _on_release(self, e):
        if self._drag is None:
            return
        x0, px0 = self._drag
        self._drag = None
        for sp in self._span_rects:
            sp.set_visible(False)
        x1 = self._xdata(e)
        if x1 is None or abs(e.x - px0) < 5:   # a click, not a drag
            self._hide_cursor()
            return
        a, b = sorted((x0, x1))
        if self.toolbar._nav_stack() is None:
            self.toolbar.push_current()     # so the toolbar's ← and double-click go back
        self.set_xlim(a, b)
        self.toolbar.push_current()

    # ---------- plot heights
    def height_of(self, key):
        return self.heights.get(key, 3 if key == "kymo" else 1)

    def _build_heights_menu(self):
        m = self.heights_menu
        m.clear()
        if not self.plot_keys:
            m.addAction("No plots").setEnabled(False)
            return
        w = QtWidgets.QWidget()
        g = QtWidgets.QGridLayout(w)
        g.setContentsMargins(10, 6, 10, 6)
        g.addWidget(QtWidgets.QLabel("<b>Order</b> (top to bottom) and <b>relative height</b>"
                                     " (1 = default for a channel)"), 0, 0, 1, 5)
        for r, key in enumerate(self.plot_keys, start=1):
            for col, (txt, d) in enumerate((("▲", -1), ("▼", 1))):
                b = QtWidgets.QToolButton(text=txt)
                b.setToolTip("Move this plot up" if d < 0 else "Move this plot down")
                b.setEnabled(0 <= r - 1 + d < len(self.plot_keys))
                b.clicked.connect(lambda _=False, key=key, d=d: (self.move_plot(key, d),
                                                                  self._build_heights_menu()))
                g.addWidget(b, r, 3 + col)
            name = "Kymograph" if key == "kymo" else key.replace("/", " / ")
            s = QtWidgets.QSlider(QtCore.Qt.Horizontal)
            s.setRange(1, 40)                 # in steps of 0.25
            s.setFixedWidth(180)
            s.setValue(int(round(self.height_of(key) * 4)))
            val = value_box(0.05, 50, 2, 0.25, width=70)
            val.setValue(self.height_of(key))
            val.setToolTip("Type a value and press Enter")

            def dragged(v, key=key, val=val):
                self.heights[key] = v / 4
                val.blockSignals(True)
                val.setValue(v / 4)
                val.blockSignals(False)
                self.apply_heights()

            def typed(v, key=key, sl=s):
                self.heights[key] = v
                sl.blockSignals(True)
                sl.setValue(int(round(min(max(v * 4, 1), 40))))
                sl.blockSignals(False)
                self.apply_heights()
            s.valueChanged.connect(dragged)
            val.valueChanged.connect(typed)
            g.addWidget(QtWidgets.QLabel(name), r, 0)
            g.addWidget(s, r, 1)
            g.addWidget(val, r, 2)
        reset = QtWidgets.QPushButton("Reset")

        def do_reset():
            self.heights.clear()
            self.order = ["kymo"]
            self.redraw(keep_view=True)
            m.close()
        reset.clicked.connect(do_reset)
        g.addWidget(reset, len(self.plot_keys) + 1, 2, 1, 3)
        act = QtWidgets.QWidgetAction(m)
        act.setDefaultWidget(w)
        m.addAction(act)

    def apply_heights(self):
        """Change the plot heights in place (keeps zoom)."""
        if not self.axes:
            return
        gs = self.axes[0].get_subplotspec().get_gridspec()
        gs.set_height_ratios([self.height_of(k) for k in self.plot_keys])
        self.canvas.draw_idle()

    def save_figure(self):
        p, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save figure", "channels.png", "PNG (*.png);;PDF (*.pdf);;SVG (*.svg)")
        if p:
            self.fig.savefig(p, dpi=300)
