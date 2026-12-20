"""Left panel: open one .h5 file and show a simplified overview of everything in it.

Sections (a simplified version of pylake's print(file)):
  Measurements      kymographs, scans, FD curves, markers, notes -> click to open
  Channels          force, distance, photon counts, positions    -> tick to plot vs time
  More channels     the remaining time traces (bead diameter, power, ...)
  Force calibration one entry per calibration                    -> click for all values
  Settings          channels with a single value (laser power, valves, ...)
"""

import datetime as dt
from pathlib import Path

from PyQt5 import QtCore, QtGui, QtWidgets

import kymo_io
import notes
import organize
import tracking
from overview import TYPE_COLOR
from widgets import info_button, show_text

ROLE = QtCore.Qt.UserRole
DEFAULT_CHANNELS = ("Force LF/Force 2x", "Distance/Distance 1")
CAL_KEYS = [("kappa (pN/nm)", "κ", "pN/nm"), ("Rd (um/V)", "Rd", "µm/V"), ("Rf (pN/V)", "Rf", "pN/V")]


def fmt_time(ns, date=False):
    t = dt.datetime.fromtimestamp(ns / 1e9)
    return t.strftime("%d %b %Y  %H:%M:%S" if date else "%H:%M:%S")


class FileBrowser(QtWidgets.QWidget):
    file_opened = QtCore.pyqtSignal(object)          # FileSummary
    item_selected = QtCore.pyqtSignal(object)        # kymo_io.Item
    channels_changed = QtCore.pyqtSignal(list)       # channel keys that are ticked

    def __init__(self, parent=None):
        super().__init__(parent)
        self.summary = None
        self.siblings = []

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        row = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton("Open file…")
        b.setShortcut(QtGui.QKeySequence.Open)
        b.clicked.connect(self.choose_file)
        self.prev_btn = QtWidgets.QToolButton(text="◀")
        self.next_btn = QtWidgets.QToolButton(text="▶")
        self.prev_btn.setToolTip("Previous file in this folder (Alt+↑)")
        self.next_btn.setToolTip("Next file in this folder (Alt+↓)")
        self.prev_btn.clicked.connect(lambda: self.step(-1))
        self.next_btn.clicked.connect(lambda: self.step(1))
        QtWidgets.QShortcut(QtGui.QKeySequence("Alt+Up"), self, lambda: self.step(-1))
        QtWidgets.QShortcut(QtGui.QKeySequence("Alt+Down"), self, lambda: self.step(1))
        row.addWidget(b, 1)
        row.addWidget(self.prev_btn)
        row.addWidget(self.next_btn)
        row.addWidget(info_button("file_tree"))
        self.hide_btn = QtWidgets.QToolButton(text="◀")
        self.hide_btn.setToolTip("Hide the file panel (Ctrl/⌘+1)")
        self.hide_btn.setStyleSheet("color: #1d5fb0; font-weight: bold; padding: 2px 6px")
        row.addWidget(self.hide_btn)
        lay.addLayout(row)

        self.sibling_combo = QtWidgets.QComboBox()
        self.sibling_combo.setToolTip("Other .h5 files in the same folder")
        self.sibling_combo.activated.connect(lambda i: self.open_file(self.siblings[i]))
        lay.addWidget(self.sibling_combo)

        self.header = QtWidgets.QLabel("No file open.")
        self.header.setWordWrap(True)
        self.header.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.header.setStyleSheet("padding: 4px; background: #f6f6f6; border-radius: 4px")
        lay.addWidget(self.header)

        self.tree = QtWidgets.QTreeWidget()
        self.tree.setHeaderLabels(["", ""])
        self.tree.setHeaderHidden(True)
        self.tree.setUniformRowHeights(True)
        self.tree.header().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        self.tree.header().setStretchLastSection(True)
        self.tree.itemClicked.connect(self._on_click)
        self.tree.itemActivated.connect(self._on_click)
        self.tree.itemChanged.connect(self._on_check)

        # notes about this file, saved automatically to <name>.notes.txt next to the .h5
        notes_w = QtWidgets.QWidget()
        nl = QtWidgets.QVBoxLayout(notes_w)
        nl.setContentsMargins(0, 4, 0, 0)
        nl.setSpacing(2)
        nh = QtWidgets.QHBoxLayout()
        nt = QtWidgets.QLabel("Notes on this file")
        nt.setStyleSheet("font-weight: bold")
        self.notes_status = QtWidgets.QLabel("")
        self.notes_status.setStyleSheet("color: #666")
        nh.addWidget(nt)
        nh.addStretch()
        nh.addWidget(self.notes_status)
        nh.addWidget(info_button("notes"))
        nl.addLayout(nh)
        self.notes_edit = QtWidgets.QPlainTextEdit()
        self.notes_edit.setPlaceholderText("Write notes about this measurement… "
                                           "(saved automatically next to the .h5 file)")
        self.notes_edit.setEnabled(False)
        self.notes_edit.textChanged.connect(self._notes_changed)
        nl.addWidget(self.notes_edit, 1)
        self._notes_timer = QtCore.QTimer(self, singleShot=True, interval=800)
        self._notes_timer.timeout.connect(self.save_notes)
        self._notes_dirty = False

        vsplit = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        vsplit.addWidget(self.tree)
        vsplit.addWidget(notes_w)
        vsplit.setStretchFactor(0, 3)
        vsplit.setStretchFactor(1, 1)
        vsplit.setSizes([600, 160])
        lay.addWidget(vsplit, 1)

        row2 = QtWidgets.QHBoxLayout()
        info = QtWidgets.QPushButton("Full file contents")
        info.setToolTip("Every group and dataset in the file (like pylake's print(file))")
        info.clicked.connect(lambda: self.summary and show_text(
            self, "File contents", kymo_io.describe(self.summary.path)))
        clear = QtWidgets.QPushButton("Untick all")
        clear.clicked.connect(self.untick_all)
        row2.addWidget(info)
        row2.addWidget(clear)
        lay.addLayout(row2)

        self._emit_timer = QtCore.QTimer(self, singleShot=True, interval=150)
        self._emit_timer.timeout.connect(lambda: self.channels_changed.emit(self.checked_channels()))

    # ---------- file selection
    def choose_file(self):
        start = (str(Path(self.summary.path).parent) if self.summary
                 else QtCore.QSettings().value("last_dir", str(Path.home())))
        p, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Open Bluelake file", start, "HDF5 (*.h5)")
        if p:
            self.open_file(p)

    def step(self, d):
        if not self.summary or not self.siblings:
            return
        cur = Path(self.summary.path)
        i = self.siblings.index(cur) if cur in self.siblings else 0
        j = i + d
        if 0 <= j < len(self.siblings):
            self.open_file(self.siblings[j])

    def open_file(self, path):
        path = Path(path)
        self.save_notes()
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            summary = kymo_io.summarize(path)
        except Exception as e:
            QtWidgets.QApplication.restoreOverrideCursor()
            QtWidgets.QMessageBox.warning(self, "Could not open file", f"{path.name}\n\n{e}")
            return
        QtWidgets.QApplication.restoreOverrideCursor()
        keep = self.checked_channels() if self.summary else list(DEFAULT_CHANNELS)
        self.summary = summary
        s = QtCore.QSettings()
        s.setValue("last_file", str(path))
        s.setValue("last_dir", str(path.parent))

        day = organize.day_folder(path)           # all files of the day, tether folders included
        self.siblings = sorted(day.rglob("*.h5"), key=lambda p: p.name.lower())
        self.sibling_combo.blockSignals(True)
        self.sibling_combo.clear()
        self._day = day
        self.sibling_combo.addItems([self._label(p) for p in self.siblings])
        if path in self.siblings:
            self.sibling_combo.setCurrentIndex(self.siblings.index(path))
        self.sibling_combo.blockSignals(False)
        i = self.siblings.index(path) if path in self.siblings else -1
        self.prev_btn.setEnabled(i > 0)
        self.next_btn.setEnabled(0 <= i < len(self.siblings) - 1)

        m = summary.meta
        extra = "".join(f"<br>{k}: {m[k]}" for k in ("Description", "Experiment") if m.get(k))
        self.header.setText(
            f"<b>{path.name}</b><br>{fmt_time(summary.start_ns, True)} · {summary.duration_s:.1f} s"
            f" · Bluelake {m.get('Bluelake version', '?')}{extra}")
        self.populate(keep)
        self.refresh_marks()
        self.load_notes()
        self.file_opened.emit(summary)
        self.channels_changed.emit(self.checked_channels())

    # ---------- notes
    def load_notes(self):
        text, where = notes.load(self.summary.path)
        self.notes_edit.blockSignals(True)
        self.notes_edit.setPlainText(text)
        self.notes_edit.blockSignals(False)
        self.notes_edit.setEnabled(True)
        self._notes_dirty = False
        self._show_notes_status(where)

    def _notes_changed(self):
        self._notes_dirty = True
        self.notes_status.setText("editing…")
        self._notes_timer.start()

    def save_notes(self):
        self._notes_timer.stop()
        if not self._notes_dirty or not self.summary:
            return
        try:
            where = notes.save(self.summary.path, self.notes_edit.toPlainText())
        except OSError as e:
            self.notes_status.setText("<span style='color:#ec4647'>not saved!</span>")
            self.notes_status.setToolTip(str(e))
            return
        self._notes_dirty = False
        self._show_notes_status(where)
        self.refresh_marks()

    def _label(self, p):
        """Drop-down text: ✔ = event tracking done (a kymograph of the file), ✎ = has notes."""
        return (("✔ " if tracking.file_done(p) else "") + ("✎ " if notes.find(p) else "")
                + (f"{p.parent.name} ▸ " if p.parent != self._day else "") + p.name)

    def refresh_marks(self, path=None):
        """Update the ✔ / ✎ marks of the current file (drop-down and measurement list)."""
        if not self.summary:
            return
        i = self.sibling_combo.currentIndex()
        if 0 <= i < len(self.siblings):
            self.sibling_combo.setItemText(i, self._label(self.siblings[i]))
        done = tracking.file_done(self.summary.path)
        it = QtWidgets.QTreeWidgetItemIterator(self.tree)
        while it.value():
            node = it.value()
            role = node.data(0, ROLE)
            if role and role[0] == "item" and role[1].group == "Kymograph":
                node.setText(1, ("✔ " if role[1].name in done else "") + role[1].name)
            it += 1

    def _show_notes_status(self, where):
        if where is None:
            self.notes_status.setText("")
            self.notes_status.setToolTip("")
            return
        local = where.parent == Path(self.summary.path).parent
        self.notes_status.setText("saved ✓" if local else "saved ✓ (in ~/C-Trap notes)")
        self.notes_status.setToolTip(f"Saved in\n{where}")

    # ---------- tree
    def _section(self, title, expanded=True):
        node = QtWidgets.QTreeWidgetItem([title, ""])
        f = node.font(0)
        f.setBold(True)
        node.setFont(0, f)
        node.setFirstColumnSpanned(True)
        self.tree.addTopLevelItem(node)
        node.setExpanded(expanded)
        return node

    def _channel_row(self, parent, ch, checked):
        it = QtWidgets.QTreeWidgetItem([ch.name, ch.describe()])
        it.setData(0, ROLE, ("channel", ch.key))
        it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
        it.setCheckState(0, QtCore.Qt.Checked if checked else QtCore.Qt.Unchecked)
        it.setForeground(1, QtGui.QBrush(QtGui.QColor("#666")))
        it.setToolTip(0, f"{ch.key}  ({ch.kind}, {ch.n:,} samples)")
        parent.addChild(it)
        return it

    def populate(self, checked_keys):
        s = self.summary
        self.tree.blockSignals(True)
        self.tree.clear()
        grey = QtGui.QBrush(QtGui.QColor("#666"))

        meas = self._section(f"Measurements ({len(s.items) + len(s.notes)})")
        for item in s.items:
            it = QtWidgets.QTreeWidgetItem([item.group, item.name])
            it.setData(0, ROLE, ("item", item))
            it.setForeground(0, QtGui.QBrush(QtGui.QColor(TYPE_COLOR.get(item.group, "#666"))))
            it.setToolTip(1, f"{item.name}\n{fmt_time(item.start_ns)}, {item.duration_s:.1f} s")
            meas.addChild(it)
        for name, text, t in s.notes:
            it = QtWidgets.QTreeWidgetItem(["Note", name])
            it.setData(0, ROLE, ("note", (name, text)))
            it.setToolTip(1, text[:500])
            meas.addChild(it)
        if not s.items and not s.notes:
            meas.addChild(QtWidgets.QTreeWidgetItem(["", "none (only channels)"]))

        by_group = {}
        for ch in s.channels:
            by_group.setdefault(ch.group, []).append(ch)
        main = [g for g in kymo_io.MAIN_GROUPS if g in by_group]
        more = [g for g in by_group if g not in kymo_io.MAIN_GROUPS]
        sec = self._section("Channels  (tick to plot vs time)")
        for g in main:
            gn = QtWidgets.QTreeWidgetItem([g, kymo_io.UNITS.get(g, "")])
            gn.setForeground(1, grey)
            sec.addChild(gn)
            for ch in by_group[g]:
                self._channel_row(gn, ch, ch.key in checked_keys)
            gn.setExpanded(g in ("Force LF", "Distance", "Photon count", "Force HF"))
        if more:
            sec2 = self._section("More channels", expanded=False)
            for g in more:
                gn = QtWidgets.QTreeWidgetItem([g, kymo_io.UNITS.get(g, "")])
                gn.setForeground(1, grey)
                sec2.addChild(gn)
                for ch in by_group[g]:
                    self._channel_row(gn, ch, ch.key in checked_keys)
                gn.setExpanded(True)

        if s.calibrations:
            cal = self._section(f"Force calibration ({len(s.calibrations)})", expanded=False)
            for c in s.calibrations:
                cn = QtWidgets.QTreeWidgetItem([f"#{c.name}", f"at {fmt_time(c.time_ns)}"
                                                if c.time_ns else ""])
                cn.setData(0, ROLE, ("calibration", c))
                cal.addChild(cn)
                for chname, vals in c.channels.items():
                    parts = [f"{lab} = {vals[k]:.3g} {u}" for k, lab, u in CAL_KEYS if k in vals]
                    r = QtWidgets.QTreeWidgetItem([chname, parts[0] if parts else ""])
                    r.setToolTip(1, "\n".join(parts))
                    r.setData(0, ROLE, ("calibration", c))
                    r.setForeground(1, grey)
                    cn.addChild(r)
                cn.setExpanded(c is s.calibrations[-1])
            if len(s.calibrations) and s.calibrations[-1].channels:
                cal.setExpanded(True)

        if s.settings:
            st = self._section("Settings (single value)", expanded=False)
            for ch in s.settings:
                unit = f" {ch.unit}" if ch.unit else ""
                r = QtWidgets.QTreeWidgetItem([f"{ch.group} / {ch.name}", f"{ch.value:.4g}{unit}"])
                r.setToolTip(0, f"set at {fmt_time(ch.start_ns)}")
                st.addChild(r)
        if s.other_groups:
            o = self._section("Not shown", expanded=False)
            for g in s.other_groups:
                o.addChild(QtWidgets.QTreeWidgetItem([g, ""]))
        self.tree.blockSignals(False)

    def checked_channels(self):
        out = []
        it = QtWidgets.QTreeWidgetItemIterator(self.tree)
        while it.value():
            node = it.value()
            data = node.data(0, ROLE)
            if data and data[0] == "channel" and node.checkState(0) == QtCore.Qt.Checked:
                out.append(data[1])
            it += 1
        return out

    def untick_all(self):
        self.tree.blockSignals(True)
        it = QtWidgets.QTreeWidgetItemIterator(self.tree)
        while it.value():
            data = it.value().data(0, ROLE)
            if data and data[0] == "channel":
                it.value().setCheckState(0, QtCore.Qt.Unchecked)
            it += 1
        self.tree.blockSignals(False)
        self._emit_timer.start()

    def select_item(self, item):
        it = QtWidgets.QTreeWidgetItemIterator(self.tree)
        while it.value():
            data = it.value().data(0, ROLE)
            if data and data[0] == "item" and data[1].key == item.key:
                self.tree.setCurrentItem(it.value())
                return
            it += 1

    def _on_check(self, node, col):
        data = node.data(0, ROLE)
        if data and data[0] == "channel":
            self._emit_timer.start()

    def _on_click(self, node, col):
        data = node.data(0, ROLE)
        if not data:
            return
        kind, val = data
        if kind == "item":
            self.item_selected.emit(val)
        elif kind == "note":
            show_text(self, f"Note: {val[0]}", val[1])
        elif kind == "calibration":
            lines = [f"Calibration #{val.name}" + (f", {fmt_time(val.time_ns, True)}" if val.time_ns else "")]
            for ch, vals in val.channels.items():
                lines.append(f"\n== {ch}")
                lines += [f"  {k}: {v:.6g}" if isinstance(v, float) else f"  {k}: {v}"
                          for k, v in vals.items()]
            show_text(self, f"Force calibration #{val.name}", "\n".join(lines))
        elif kind == "channel" and col == 1:
            node.setCheckState(0, QtCore.Qt.Unchecked if node.checkState(0) == QtCore.Qt.Checked
                               else QtCore.Qt.Checked)
