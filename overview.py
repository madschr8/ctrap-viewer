"""Overview tab: a grid of thumbnails for every item in a folder, grouped by tether."""

import datetime as dt
import multiprocessing as mp
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from PyQt5 import QtCore, QtGui, QtWidgets

import thumbnails
from widgets import info_button

TYPE_COLOR = {"Kymograph": "#6a4ce2", "Scan": "#00b894", "FD Curve": "#257de0", "Marker": "#f47230"}


def item_time(item):
    return dt.datetime.fromtimestamp(item.start_ns / 1e9)


def _render_job(item):
    return thumbnails.render(item)


class FlowLayout(QtWidgets.QLayout):
    """Lays out widgets left to right, wrapping to new rows (Qt's standard flow layout)."""

    def __init__(self, parent=None, spacing=8):
        super().__init__(parent)
        self._items = []
        self.setSpacing(spacing)
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return QtCore.Qt.Orientations(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self._do_layout(QtCore.QRect(0, 0, w, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        s = QtCore.QSize()
        for it in self._items:
            s = s.expandedTo(it.minimumSize())
        return s

    def _do_layout(self, rect, test):
        x, y, row_h = rect.x(), rect.y(), 0
        sp = self.spacing()
        for it in self._items:
            hint = it.sizeHint()
            if x + hint.width() > rect.right() and row_h > 0:
                x, y, row_h = rect.x(), y + row_h + sp, 0
            if not test:
                it.setGeometry(QtCore.QRect(QtCore.QPoint(x, y), hint))
            x += hint.width() + sp
            row_h = max(row_h, hint.height())
        return y + row_h - rect.y()


class Tile(QtWidgets.QToolButton):
    def __init__(self, item, size):
        super().__init__()
        self.item = item
        self.setToolButtonStyle(QtCore.Qt.ToolButtonTextUnderIcon)
        self.setIconSize(size)
        self.setFixedWidth(size.width() + 12)
        self.setAutoRaise(True)
        t = item_time(item).strftime("%H:%M:%S")
        fm = QtGui.QFontMetrics(self.font())
        name = fm.elidedText(item.name, QtCore.Qt.ElideRight, size.width())
        self.setText(f"{t}  ·  {item.group}\n{name}")
        self.setToolTip(f"{item.group}: {item.name}\n{Path(item.path).name}\n"
                        f"{item_time(item):%Y-%m-%d %H:%M:%S}, {item.duration_s:.1f} s")
        c = TYPE_COLOR.get(item.group, "#999999")
        self.setStyleSheet(f"QToolButton {{ border-top: 3px solid {c}; padding: 4px; }}"
                           "QToolButton:hover { background: #eef3fb; }")
        ph = QtGui.QPixmap(size)
        ph.fill(QtGui.QColor("#f2f2f2"))
        p = QtGui.QPainter(ph)
        p.setPen(QtGui.QColor("#9c9c9c"))
        p.drawText(ph.rect(), QtCore.Qt.AlignCenter, "loading…")
        p.end()
        self.setIcon(QtGui.QIcon(ph))

    def set_image(self, png):
        self.setIcon(QtGui.QIcon(QtGui.QPixmap(png)))


class OverviewPanel(QtWidgets.QWidget):
    open_item = QtCore.pyqtSignal(object)
    _done = QtCore.pyqtSignal(str, str)   # item key, png path

    def __init__(self, parent=None):
        super().__init__(parent)
        self.items = []
        self.tiles = {}
        self._pool = None
        self._futures = []
        self._pending = 0
        self._done.connect(self._on_done)
        self.thumb_size = QtCore.QSize(320, 230)

        # controls wrap onto more lines when the window is narrow (never force it wider)
        top_w = QtWidgets.QWidget()
        top = FlowLayout(top_w, spacing=6)
        self.title = QtWidgets.QLabel("Open a folder to see an overview of all measurements.")
        self.title.setStyleSheet("font-weight: bold; font-size: 14px")
        self.title.setWordWrap(True)
        self.group_by = QtWidgets.QComboBox()
        self.group_by.addItems(["Group by DNA tether", "Chronological"])
        self.group_by.currentIndexChanged.connect(self.rebuild)
        self.filter = {}
        for g in TYPE_COLOR:
            cb = QtWidgets.QCheckBox(g)
            cb.setChecked(True)
            cb.setStyleSheet(f"QCheckBox {{ border-bottom: 3px solid {TYPE_COLOR[g]}; }}")
            cb.toggled.connect(self.rebuild)
            self.filter[g] = cb
            top.addWidget(cb)
        top.addWidget(self.group_by)
        self.progress = QtWidgets.QLabel()
        top.addWidget(self.progress)
        pdf = QtWidgets.QPushButton("Export PDF…")
        pdf.clicked.connect(self.export_pdf)
        top.addWidget(pdf)
        top.addWidget(info_button("overview"))

        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(self.title)
        lay.addWidget(top_w)
        lay.addWidget(self.scroll, 1)
        self.rebuild()

    # ---------- content
    def set_items(self, items, title):
        self.items = sorted(items, key=lambda it: it.start_ns)
        self.title.setText(title)
        self.rebuild()
        self.request_thumbnails()

    def visible_items(self):
        return [it for it in self.items if self.filter.get(it.group, None) is None
                or self.filter[it.group].isChecked()]

    def groups(self):
        items = self.visible_items()
        if self.group_by.currentIndex() == 1 or not any(it.tether for it in items):
            out = {}
            for it in items:
                day = item_time(it).strftime("%Y-%m-%d")
                out.setdefault(day, []).append(it)
            return list(out.items())
        out, other = {}, []
        for it in items:
            if it.tether:
                out.setdefault(f"DNA {it.tether}", []).append(it)
            else:
                other.append(it)
        groups = list(out.items())
        if other:
            groups.append(("Other", other))
        return groups

    def rebuild(self):
        body = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(body)
        self.tiles = {}
        for label, items in self.groups():
            t0, t1 = item_time(items[0]), item_time(items[-1])
            head = QtWidgets.QLabel(f"<b>{label}</b> &nbsp; <span style='color:#666'>"
                                    f"{len(items)} item(s), {t0:%H:%M}–{t1:%H:%M}</span>")
            head.setStyleSheet("font-size: 13px; padding-top: 8px; border-bottom: 1px solid #ddd")
            v.addWidget(head)
            w = QtWidgets.QWidget()
            flow = FlowLayout(w)
            for it in items:
                tile = Tile(it, self.thumb_size)
                tile.clicked.connect(lambda _=False, it=it: self.open_item.emit(it))
                png = thumbnails.cache_path(it) if Path(it.path).exists() else None
                if png and png.exists():
                    tile.set_image(str(png))
                flow.addWidget(tile)
                self.tiles[it.key] = tile
            v.addWidget(w)
        v.addStretch()
        self.scroll.setWidget(body)

    # ---------- thumbnails in worker processes
    def request_thumbnails(self):
        for f in self._futures:
            f.cancel()
        self._futures = []
        todo = []
        for it in self.items:
            try:
                if not thumbnails.cache_path(it).exists():
                    todo.append(it)
            except OSError:
                continue
        # small items first so the overview fills quickly; kymographs last
        todo.sort(key=lambda it: (it.group == "Kymograph", it.start_ns))
        self._pending = len(todo)
        self._update_progress()
        if not todo:
            return
        if self._pool is None:
            self._pool = ProcessPoolExecutor(max_workers=2, mp_context=mp.get_context("spawn"))
        for it in todo:
            fut = self._pool.submit(_render_job, it)
            fut.add_done_callback(lambda f, key=it.key: self._emit_done(key, f))
            self._futures.append(fut)

    def _emit_done(self, key, fut):
        if fut.cancelled():
            return
        try:
            png = fut.result()
        except Exception:
            png = ""
        self._done.emit(key, png)

    def _on_done(self, key, png):
        self._pending = max(0, self._pending - 1)
        self._update_progress()
        tile = self.tiles.get(key)
        if tile and png:
            tile.set_image(png)

    def _update_progress(self):
        self.progress.setText(f"rendering {self._pending} preview(s)…" if self._pending else "")

    def shutdown(self):
        if self._pool:
            self._pool.shutdown(wait=False, cancel_futures=True)

    # ---------- export
    def export_pdf(self):
        if not self.items:
            return
        p, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Export overview", "overview.pdf", "PDF (*.pdf)")
        if not p:
            return
        import matplotlib.image as mpimg
        from matplotlib.backends.backend_pdf import PdfPages
        from matplotlib.figure import Figure

        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            cols = 3
            with PdfPages(p) as pdf:
                for label, items in self.groups():
                    for start in range(0, len(items), 12):
                        chunk = items[start:start + 12]
                        fig = Figure(figsize=(11.7, 8.3))
                        fig.suptitle(f"{self.title.text()} — {label}", fontsize=12, x=0.02, ha="left")
                        for i, it in enumerate(chunk):
                            ax = fig.add_subplot(4, cols, i + 1)
                            ax.axis("off")
                            png = thumbnails.render(it)
                            ax.imshow(mpimg.imread(png))
                            ax.set_title(f"{item_time(it):%H:%M:%S} {it.group}\n{it.name}",
                                         fontsize=7, loc="left")
                        fig.subplots_adjust(0.02, 0.02, 0.98, 0.92, 0.05, 0.35)
                        pdf.savefig(fig)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
