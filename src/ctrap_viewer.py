"""C-Trap data viewer: open a Lumicks Bluelake .h5 file, see what it contains, and look at its
kymographs, confocal scans, force-distance curves and channels.

Run:  python ctrap_viewer.py [file.h5]
"""

import sys
import threading
import time
import traceback
from pathlib import Path

from PyQt5 import QtCore, QtGui, QtWidgets

from channels_panel import ChannelsPanel
from fd_panel import FDPanel
from file_browser import FileBrowser
from kymo_panel import KymoPanel
from overview import OverviewPanel
from scan_panel import ScanPanel
from widgets import VerticalButton
import organize


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, arg=None):
        super().__init__()
        self.setWindowTitle("C-Trap viewer")
        self.resize(1600, 950)
        self.setAcceptDrops(True)
        self._overview_folder = None

        self.browser = FileBrowser()
        self.kymo = KymoPanel()
        self.scan = ScanPanel()
        self.fd = FDPanel()
        self.channels = ChannelsPanel(self.kymo)
        self.overview = OverviewPanel()
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.addTab(self.kymo, "Kymograph")
        self.tabs.addTab(self.scan, "Confocal scan")
        self.tabs.addTab(self.fd, "Force / FD")
        self.tabs.addTab(self.channels, "Channels vs time")
        self.tabs.addTab(self.overview, "Folder overview")
        self.panel_for = {"Kymograph": self.kymo, "Scan": self.scan,
                          "FD Curve": self.fd, "Marker": self.fd}

        # a blue strip at the left edge brings back the hidden file panel; each tab has its own
        # strip for its settings column
        self.files_strip = VerticalButton("Show files")
        self.files_strip.setToolTip("Show the file panel (Ctrl/⌘+1)")
        # long tab bars scroll instead of forcing the window wider
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setElideMode(QtCore.Qt.ElideNone)
        split = self.main_split = QtWidgets.QSplitter()
        split.addWidget(self.browser)
        split.addWidget(self.tabs)
        split.setStretchFactor(1, 1)
        split.setSizes([460, 1140])
        central = QtWidgets.QWidget()
        cl = QtWidgets.QHBoxLayout(central)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        cl.addWidget(self.files_strip)
        cl.addWidget(split, 1)
        self.setCentralWidget(central)

        self.browser.file_opened.connect(self.on_file_opened)
        self.browser.item_selected.connect(self.show_item)
        self.browser.channels_changed.connect(self.on_channels_changed)
        self.kymo.tracks.done_changed.connect(self.browser.refresh_marks)
        self.overview.open_item.connect(self.open_from_overview)
        self.tabs.currentChanged.connect(self.on_tab)
        self.channels.kymo_toggled.connect(self.place_kymo_settings)
        self._build_view_controls()
        self.statusBar().showMessage("Open a .h5 file (Ctrl/⌘+O) or drop one onto the window.")

        if arg:
            QtCore.QTimer.singleShot(0, lambda: self.open_path(arg))
        else:
            last = QtCore.QSettings().value("last_file")
            if last:
                QtCore.QTimer.singleShot(0, lambda: self.reopen_last(last))

    def reopen_last(self, last, timeout_s=5):
        """Reopen the last file, checking first in a thread that its drive answers: a hung
        network mount (ERDA) would otherwise freeze the app before its window appears."""
        found = []

        def check():
            try:
                found.append(Path(last).is_file())
            except OSError:              # e.g. "Device not configured": the mount has dropped
                found.append(None)
        threading.Thread(target=check, daemon=True).start()
        t_end = time.monotonic() + timeout_s

        def poll():
            if found:
                if found[0]:
                    self.browser.open_file(last)
                elif found[0] is None:
                    self.statusBar().showMessage(f"Did not reopen {Path(last).name}: its drive is not "
                                                 "available (is the ERDA mount connected?).")
            elif time.monotonic() < t_end:
                QtCore.QTimer.singleShot(100, poll)
            else:
                self.statusBar().showMessage(f"Did not reopen {Path(last).name}: its drive is not "
                                             "responding (is the ERDA mount connected?).")
        poll()

    def organise_day(self):
        """Show organize.plan() for the current day folder and move the files after confirmation."""
        cur = self.browser.summary.path if self.browser.summary else QtCore.QSettings().value("last_dir")
        if not cur:
            return
        day = organize.day_folder(cur)
        moves = organize.plan(day)
        if not moves:
            QtWidgets.QMessageBox.information(self, "Organise day folder", f"{day.name}: already organised.")
            return
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle("Organise day folder")
        box.setText(f"Move {len(moves)} file(s) in “{day.name}” into one folder per tether?\n"
                    "Files are only moved (never changed or deleted); see Details for the plan.")
        box.setDetailedText(organize.describe(day, moves))
        box.setStandardButtons(QtWidgets.QMessageBox.Ok | QtWidgets.QMessageBox.Cancel)
        if box.exec_() != QtWidgets.QMessageBox.Ok:
            return
        self.kymo.tracks.flush()            # pending CSVs first (they move with the files)
        moved, skipped = organize.apply(moves)
        if skipped:
            QtWidgets.QMessageBox.warning(self, "Organise day folder", "Not moved:\n" + "\n".join(
                f"{s.name}: {r}" for s, r in skipped))
        self._overview_folder = None
        new = dict(moved).get(Path(cur)) if self.browser.summary else None
        if new:
            self.browser.open_file(new)

    def open_path(self, p):
        p = Path(p)
        if p.is_dir():
            files = sorted(p.rglob("*.h5"), key=lambda x: x.name.lower())
            if files:
                self.browser.open_file(files[0])
        elif p.suffix.lower() == ".h5" and p.exists():
            self.browser.open_file(p)

    def on_file_opened(self, summary):
        self.setWindowTitle(f"C-Trap viewer — {Path(summary.path).name}")
        self.channels.set_file(summary)
        if self.tabs.currentWidget() is self.overview:
            self.update_overview()
        openable = [it for it in summary.items if it.group in self.panel_for]
        # prefer the measurement the file is named after: Kymograph/Scan/FD before a Marker
        openable.sort(key=lambda it: (it.group == "Marker", it.start_ns))
        if openable:
            self.show_item(openable[0])
            self.browser.select_item(openable[0])
        else:
            self.tabs.setCurrentWidget(self.channels)
        self.place_kymo_settings()

    def on_channels_changed(self, keys):
        self.channels.set_channels(keys)

    def on_tab(self, _):
        if self.tabs.currentWidget() is self.overview:
            self.update_overview()
        self.place_kymo_settings()

    # ---------- show/hide panels
    def _build_view_controls(self):
        st = QtCore.QSettings()
        self.act_files = QtWidgets.QAction("File panel", self, checkable=True)
        self.act_files.setShortcut("Ctrl+1")
        self.act_files.setToolTip("Show/hide the file contents on the left (Ctrl/⌘+1)")
        self.act_settings = QtWidgets.QAction("Settings panel", self, checkable=True)
        self.act_settings.setShortcut("Ctrl+2")
        self.act_settings.setToolTip("Show/hide the settings next to the plot (Ctrl/⌘+2)")
        self.act_files.setChecked(st.value("show_files", True, type=bool))
        self.act_settings.setChecked(st.value("show_settings", True, type=bool))
        self.act_files.toggled.connect(self.apply_visibility)
        self.act_settings.toggled.connect(self.apply_visibility)
        fmenu = self.menuBar().addMenu("File")
        act = fmenu.addAction("Organise day folder by tether…")
        act.setToolTip("Move the files of the current day folder into one folder per DNA tether")
        act.triggered.connect(self.organise_day)
        menu = self.menuBar().addMenu("View")
        menu.addAction(self.act_files)
        menu.addAction(self.act_settings)
        corner = QtWidgets.QWidget()
        cl = QtWidgets.QHBoxLayout(corner)
        cl.setContentsMargins(0, 0, 4, 0)
        cl.setSpacing(4)
        self.files_btn = QtWidgets.QToolButton()
        self.settings_btn = QtWidgets.QToolButton()
        for b, act in ((self.files_btn, self.act_files), (self.settings_btn, self.act_settings)):
            b.setCheckable(True)
            b.setChecked(act.isChecked())
            b.toggled.connect(act.setChecked)
            act.toggled.connect(b.setChecked)
            b.setCursor(QtCore.Qt.PointingHandCursor)
            cl.addWidget(b)
        self.tabs.setCornerWidget(corner, QtCore.Qt.TopRightCorner)
        # every way to hide/show a panel goes through the two actions
        self.browser.hide_btn.clicked.connect(lambda: self.act_files.setChecked(False))
        self.files_strip.clicked.connect(lambda: self.act_files.setChecked(True))
        for p in (self.kymo, self.scan, self.fd, self.channels):
            p.settings_strip.clicked.connect(lambda: self.act_settings.setChecked(True))
        for p in (self.kymo, self.scan, self.fd):
            p.settings_area.hide_btn.clicked.connect(lambda: self.act_settings.setChecked(False))
        # constant button widths, so the text change Hide <-> Show never resizes anything
        for b, texts in ((self.files_btn, ("◀ Files", "▶ Files")),
                         (self.settings_btn, ("◀ Settings", "▶ Settings"))):
            f = b.font()
            f.setBold(True)
            fm = QtGui.QFontMetrics(f)
            b.setFixedWidth(max(fm.horizontalAdvance(t) for t in texts) + 28)
        self.apply_visibility()

    def apply_visibility(self, *_):
        show_files = self.act_files.isChecked()
        show_settings = self.act_settings.isChecked()
        QtCore.QSettings().setValue("show_files", show_files)
        QtCore.QSettings().setValue("show_settings", show_settings)
        self.browser.setVisible(show_files)
        self.files_strip.setVisible(not show_files)
        for p in (self.kymo, self.scan, self.fd):
            p.settings_area.setVisible(show_settings)
            p.settings_strip.setVisible(not show_settings)
        on = ("QToolButton { padding: 3px 8px; border: 1px solid #c7c7c7; border-radius: 4px; }"
              "QToolButton:hover { background: #eef3fb; }")
        off = ("QToolButton { padding: 3px 8px; border: 1px solid #1d5fb0; border-radius: 4px;"
               " background: #1d5fb0; color: white; font-weight: bold; }")
        self.files_btn.setText("◀ Files" if show_files else "▶ Files")
        self.settings_btn.setText("◀ Settings" if show_settings else "▶ Settings")
        self.files_btn.setToolTip(("Hide" if show_files else "Show") + " the file panel (Ctrl/⌘+1)")
        self.settings_btn.setToolTip(("Hide" if show_settings else "Show") + " the settings (Ctrl/⌘+2)")
        self.files_btn.setStyleSheet(on if show_files else off)
        self.settings_btn.setStyleSheet(on if show_settings else off)
        self.place_kymo_settings()

    def place_kymo_settings(self):
        """The Kymograph tab's settings are shared with the Channels tab when it shows the kymograph."""
        area = self.kymo.settings_area
        holder = self.channels.settings_holder
        want_here = (self.tabs.currentWidget() is self.channels and self.channels.show_kymo.isChecked()
                     and self.channels.kymo_data() is not None)
        if want_here and area.parent() is not holder:
            sizes = self.channels.split.sizes()
            holder.layout().addWidget(area)
            if sizes[0] == 0:
                self.channels.split.setSizes([380, max(sizes[1] - 380, 400)])
        elif not want_here and area.parent() is holder:
            self.kymo.split.insertWidget(0, area)
        holder.setVisible(want_here and self.act_settings.isChecked())
        self.channels.settings_strip.setVisible(want_here and not self.act_settings.isChecked())

    def update_overview(self):
        """Thumbnails of all files in the open file's folder (rendered only when the tab is shown)."""
        s = self.browser.summary
        if not s:
            return
        folder = organize.day_folder(s.path)      # the whole day, tether folders included
        if folder == self._overview_folder:
            return
        self._overview_folder = folder
        import kymo_io
        items = []
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            for f in sorted(folder.rglob("*.h5"), key=lambda x: x.name.lower()):
                try:
                    items += kymo_io.list_items(f)
                except Exception as e:
                    print(f"Skipping {f.name}: {e}", file=sys.stderr)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        self.overview.set_items(items, folder.name)

    def open_from_overview(self, item):
        if not self.browser.summary or Path(self.browser.summary.path) != Path(item.path):
            self.browser.open_file(item.path)
        self.browser.select_item(item)
        self.show_item(item)

    def show_item(self, item):
        panel = self.panel_for.get(item.group)
        if panel is None:
            return
        self.statusBar().showMessage(f"Loading {item.group}: {item.name} …")
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        QtWidgets.QApplication.processEvents()
        try:
            panel.show_item(item)
            # when correlating in the Channels tab, a new kymograph just replaces the one on top
            stay = (self.tabs.currentWidget() is self.channels and item.group == "Kymograph"
                    and self.channels.show_kymo.isChecked())
            if not stay:
                self.tabs.setCurrentWidget(panel)
            self.statusBar().showMessage(f"{Path(item.path).name}  —  {item.group}: {item.name}")
        except Exception as e:
            traceback.print_exc()
            self.statusBar().showMessage(f"Could not load {item.name}: {e}")
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()

    # drag a .h5 file (or a folder: opens its first file) onto the window
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        urls = e.mimeData().urls()
        if urls:
            self.open_path(urls[0].toLocalFile())

    def closeEvent(self, e):
        self.browser.save_notes()
        self.overview.shutdown()
        super().closeEvent(e)


def main():
    QtCore.QCoreApplication.setOrganizationName("PUK")
    QtCore.QCoreApplication.setApplicationName("C-Trap viewer")
    app = QtWidgets.QApplication(sys.argv)
    w = MainWindow(sys.argv[1] if len(sys.argv) > 1 else None)
    w.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
