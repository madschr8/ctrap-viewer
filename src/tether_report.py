"""Printable A4 overview of C-Trap data: a few pages per tether, for one or more day folders.

Usage:
    python tether_report.py <output.pdf> <day folder> [<day folder> ...] [--only DNA1.0 DNA2.0 ...]

Day folders are taken in date order. For each tether folder (e.g. DNA1.0) in a day folder:
  page 1: the heading ("DNA 1") and a black line, then the kymograph with force, distance,
          stage position and laser power below it on a shared time axis (further kymographs
          get a page each);
  last page: the FD curves and confocal scans in one row at the top, and a black line
          closing the section (no FD curves or scans: the line closes the last kymograph page).
Markers that no kymograph covers are plotted as FD curves. Sections follow recording time.
A tether with no kymograph gets one page: heading, FD curves and scans, closing line.
Every tether starts on a new page; each page names its day folder at the bottom right.
--only takes tether folder names to include only those; --channels Red shows only the red channel
on the kymographs (default: all); --hide-heading <folder> leaves that section's heading blank.
"""

import argparse
import re
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.ticker  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.backends.backend_pdf import PdfPages  # noqa: E402

import kymo_io  # noqa: E402
from thumbnails import _composite  # noqa: E402

A4 = (8.27, 11.69)    # inches, portrait
MARGIN = 0.5          # inches: side margin; the heading line and the closing line span the page within it
EDGE = MARGIN        # inches kept free around the kymograph figure, in line with the black lines
HEAD = 0.95           # inches at the top of a tether's first page for the heading and its line
POINTS = 500          # points per channel trace, block-averaged (as the viewer setting)
LINE = "#257de0"
FD_COLORS = ["#257de0", "#ec4647", "#008a17", "#9c6ade", "#e08a25"]
KYMO_MIN, KYMO_MAX, KYMO_GAMMA = 0.0, 2.0, 1.0   # photon counts per pixel, as in the viewer
KYMO_CHANNELS = ("Red", "Green", "Blue")   # colour channels shown on kymographs (--channels)
CH_RGB = {"Red": (1, 0, 0), "Green": (0, 1, 0), "Blue": (0.2, 0.5, 1)}
STAGE = ("Diagnostics/Microstage position X", "Diagnostics/Microstage position Y")
TRACES = [  # (channel, label, unit, small panel)
    (kymo_io.DEFAULT_FORCE, "Force 2x", "pN", False),
    (kymo_io.DEFAULT_DISTANCE, "Distance", "µm", False),
    (STAGE[0], "Stage X", "", True),
    (STAGE[1], "Stage Y", "", True),
    ("Confocal diagnostics/Excitation Laser Red", "Red laser", "", True),
    ("Confocal diagnostics/Excitation Laser Green", "Green laser", "", True),
]
plt.rcParams.update({"font.size": 6, "axes.spines.top": False, "axes.spines.right": False,
                     "axes.linewidth": 0.5, "xtick.major.width": 0.5, "ytick.major.width": 0.5,
                     "xtick.major.size": 2, "ytick.major.size": 2, "pdf.fonttype": 42})


# --------------------------------------------------------------------------- data
def items_in(folder):
    out = []
    for p in sorted(Path(folder).glob("*.h5")):
        out += kymo_io.list_items(str(p))
    return sorted(out, key=lambda it: it.start_ns)


def _first_time(folder):
    """Earliest Bluelake timestamp in the folder's file names (YYYYMMDD-HHMMSS ...)."""
    stamps = [m.group(0) for p in Path(folder).glob("*.h5") if (m := re.match(r"\d{8}-\d{6}", p.name))]
    return min(stamps) if stamps else "~"


def tether_folders(day):
    """Subfolders holding .h5 files, in recording order (by the time in their file names), then by
    name in natural order (DNA2 before DNA10)."""
    nat = lambda p: [int(s) if s.isdigit() else s.lower() for s in re.split(r"(\d+)", p.name)]
    return sorted([p for p in Path(day).iterdir() if p.is_dir() and any(p.glob("*.h5"))],
                  key=lambda p: (_first_time(p), nat(p)))


def heading(folder):
    """'DNA1.0' -> 'DNA 1', 'DNA2.1' -> 'DNA 2.1'; any other folder name as it is."""
    m = re.match(r"DNA\s*(\d+(?:\.\d+)?)$", Path(folder).name, re.I)
    if not m:
        return Path(folder).name
    n = m.group(1)
    return "DNA " + (n[:-2] if n.endswith(".0") else n)


def _title(fig, title):
    """Heading and the black line that opens a tether section."""
    t = fig.text(MARGIN / A4[0], 1 - 0.4 / A4[1], title, fontsize=14, weight="bold", va="top")
    room = 0.92 * (A4[0] - 2 * MARGIN) * fig.dpi     # with some slack: saved fonts measure a bit wider
    r = fig.canvas.get_renderer()
    while t.get_window_extent(r).width > room and t.get_fontsize() > 7:   # long names: smaller
        t.set_fontsize(t.get_fontsize() - 0.5)
    _rule(fig, A4[1] - HEAD + 0.15)


def _load(item, key, start_ns, stop_ns, max_points):
    t, v = kymo_io.load_channel(item.path, key, start_ns, stop_ns, max_points)
    return np.asarray(t, float), np.asarray(v, float)


def kymo_rgb(k, max_cols=2000):
    """RGB composite with fixed contrast (KYMO_MIN..KYMO_MAX counts per pixel, gamma), applied at full
    resolution like the viewer does, then averaged in time down to at most max_cols columns."""
    rgb = None
    for ch, a in k.images.items():
        if ch not in KYMO_CHANNELS:
            continue
        x = np.clip((a.astype(float) - KYMO_MIN) / (KYMO_MAX - KYMO_MIN), 0, 1) ** (1 / KYMO_GAMMA)
        layer = x[..., None] * np.array(CH_RGB[ch])
        rgb = layer if rgb is None else rgb + layer
    rgb = np.clip(rgb, 0, 1)
    b = max(1, rgb.shape[1] // max_cols)
    n = (rgb.shape[1] // b) * b
    return rgb[:, :n].reshape(rgb.shape[0], n // b, b, 3).mean(axis=2), b


# --------------------------------------------------------------------------- pages
def _rule(fig, y_in):
    """The black line that opens and closes a tether section, y_in inches from the bottom."""
    m = MARGIN / A4[0]
    fig.add_artist(plt.Line2D([m, 1 - m], [y_in / A4[1]] * 2, color="#222", lw=1.2))


def kymo_page(item, title=None, close=False):
    """An A4 page: kymograph with the channel traces below, from when the stage stopped.
    With a title, the page opens the tether: heading and black line above the figure.
    With close, the black line that ends the section goes under the figure."""
    k = kymo_io.load_kymo(item.path, item.name)
    rgb, b = kymo_rgb(k)
    t0 = (k.line_start_ns[0] - k.start_ns) / 1e9
    t1 = t0 + rgb.shape[1] * b * k.line_time_s
    t_end = (k.stop_ns - k.start_ns) / 1e9
    # start where the stage has stopped moving: its last logged position within the recording
    start_ns, stage_last = k.start_ns, {}
    for key in STAGE:
        try:
            t, v = _load(item, key, k.start_ns, k.stop_ns, 10 ** 6)
            if len(t):
                stage_last[key] = v[-1]
                if t[-1] < k.stop_ns:
                    start_ns = max(start_ns, int(t[-1]))
        except Exception:
            pass
    t_start = (start_ns - k.start_ns) / 1e9
    traces = []
    for key, label, unit, small in TRACES:
        try:
            if key in STAGE:          # logged only while moving: it holds its last value
                if key not in stage_last:
                    continue
                t = np.array([start_ns, k.stop_ns], float)
                v = np.array([stage_last[key]] * 2)
            else:
                t, v = _load(item, key, start_ns, k.stop_ns, POINTS)
            if len(t):
                traces.append(((t - k.start_ns) / 1e9, v, key, label, unit, small))
        except Exception:
            pass

    fig = plt.figure(figsize=A4, layout="constrained")
    top = (HEAD + 0.1) if title else EDGE
    bottom = EDGE + 0.15 if close else EDGE
    fig.get_layout_engine().set(w_pad=0.02, h_pad=0.02, hspace=0, wspace=0,
                                rect=(EDGE / A4[0], bottom / A4[1], 1 - 2 * EDGE / A4[0],
                                      1 - (bottom + top) / A4[1]))
    if title:
        _title(fig, title)
    if close:
        _rule(fig, EDGE)
    ratios = [4.2] + [0.45 if tr[5] else 1.2 for tr in traces]
    axes = fig.subplots(len(ratios), 1, sharex=True, height_ratios=ratios)
    axes = np.atleast_1d(axes)
    axes[0].imshow(rgb, aspect="auto", interpolation="nearest",
                   extent=(t0, t1, rgb.shape[0] * k.pixel_size_um, 0))
    axes[0].set_ylabel("Position (µm)")
    shown = [c for c in KYMO_CHANNELS if c in k.images]
    chans = "" if len(shown) == len(k.images) else "   ·   " + " + ".join(shown) + " only"
    axes[0].set_title(f"{item.name}   ·   min {KYMO_MIN:g}, max {KYMO_MAX:g}, gamma {KYMO_GAMMA:g}{chans}",
                      loc="left", fontsize=7)
    for ax, (t, v, key, label, unit, small) in zip(axes[1:], traces):
        ax.plot(t, v, lw=0.6, color=LINE, drawstyle="steps-post" if kymo_io.is_step(key) else "default")
        ax.set_ylabel(label + (f" ({unit})" if unit else ""))
        ax.grid(alpha=0.25, lw=0.4)
        ax.ticklabel_format(axis="y", useOffset=False)   # plain values, no "+1.35e1" above the axis
        if small:
            ax.yaxis.set_major_locator(matplotlib.ticker.MaxNLocator(2))
            ax.tick_params(axis="y", labelsize=5)
            ax.margins(y=0.3)
            ax.set_ylabel(ax.get_ylabel(), rotation=0, ha="right", va="center")
            lo, hi = np.nanmin(v), np.nanmax(v)
            if hi - lo < 1e-9:         # constant: a small band around the value
                pad = max(abs(lo) * 0.05, 0.5)
                ax.set_ylim(lo - pad, hi + pad)
                ax.set_yticks([lo])
    for ax in axes:                    # time labels under every panel
        ax.tick_params(axis="x", labelbottom=True, labelsize=5, pad=1)
    fig.align_ylabels(axes)
    axes[-1].set_xlabel("Time since start of recording (s)")
    axes[-1].set_xlim(t_start, t_end)
    return fig


def fd_scan_page(fds, scans, title=None):
    """FD curves (left) and confocal scans (right) at the top of the page, then the closing line.
    With a title (a tether without kymographs), the heading and its line come first."""
    fig = plt.figure(figsize=A4)
    m = MARGIN / A4[0]
    top = 0.5
    if title:
        _title(fig, title)
        top = HEAD + 0.25
    # FD curves keep their width when there are no scans; scans alone use the whole row
    band = fig.add_gridspec(1, 2 if fds else 1, width_ratios=[1, 1.9] if fds else [1],
                            left=m + 0.05, right=1 - m, bottom=1 - (top + 3.4) / A4[1], top=1 - top / A4[1],
                            wspace=0.25)
    _rule(fig, A4[1] - top - 3.85)
    if fds:
        ax = fig.add_subplot(band[0, 0])
        for it, col in zip(fds, FD_COLORS):
            fd = kymo_io.load_item_fd(it)
            ax.plot(fd.distance_um, fd.force_pN, ".", ms=1.2, color=col, label=it.name)
        ax.set_xlabel("Distance (µm)")
        ax.set_ylabel("Force 2x (pN)")
        ax.grid(alpha=0.25, lw=0.4)
        ax.legend(frameon=False, markerscale=4, fontsize=5.5, loc="upper left")
        ax.set_title("FD curves", fontsize=7, loc="left")
    if scans:
        sub = band[0, -1].subgridspec(len(scans), 1, hspace=0.55)
        for i, it in enumerate(scans):
            s = kymo_io.load_scan(it.path, it.name)
            ax = fig.add_subplot(sub[i, 0])
            rgb = _composite({c: a.sum(axis=0) for c, a in s.images.items()}, 99.0)
            ny, nx = rgb.shape[:2]
            ax.imshow(rgb, interpolation="nearest",
                      extent=(0, nx * s.pixel_size_um[0], ny * s.pixel_size_um[1], 0))
            ax.set_title(it.name, fontsize=7, loc="left")
            ax.set_ylabel(f"{s.axes[1]} (µm)")
            if i == len(scans) - 1:
                ax.set_xlabel(f"{s.axes[0]} (µm)")
    return fig


def tether_pages(folder, show_heading=True):
    items = items_in(folder)
    kymos = [it for it in items if it.group == "Kymograph"]
    scans = [it for it in items if it.group == "Scan"]
    # a marker that no kymograph covers is plotted as an FD curve (e.g. an FD measurement saved as a
    # marker); one over a kymograph's time adds nothing
    covered = lambda m: any(k.start_ns < m.stop_ns and m.start_ns < k.stop_ns for k in kymos)
    fds = [it for it in items if it.group == "FD Curve" or (it.group == "Marker" and not covered(it))]
    title = heading(folder) if show_heading else " "   # blank: keeps the space and the line
    for i, it in enumerate(kymos):
        last = i == len(kymos) - 1
        yield kymo_page(it, title if i == 0 else None, close=last and not (fds or scans))
    if fds or scans or not kymos:
        yield fd_scan_page(fds, scans, None if kymos else title)


def main(out, days, only=(), hide_heading=()):
    days = sorted((Path(d) for d in days), key=lambda d: d.name)   # folder names start with the date
    with PdfPages(out) as pdf:
        for day in days:
            for folder in tether_folders(day):
                if only and folder.name not in only:
                    continue
                print(day.name, folder.name)
                for fig in tether_pages(folder, folder.name not in hide_heading):
                    fig.text(1 - MARGIN / A4[0], 0.2 / A4[1], day.name, ha="right", fontsize=6, color="#888")
                    pdf.savefig(fig)
                    plt.close(fig)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out")
    ap.add_argument("days", nargs="+")
    ap.add_argument("--only", nargs="*", default=())
    ap.add_argument("--hide-heading", nargs="+", default=(), metavar="FOLDER",
                    help="tether folder names whose heading is left blank (space for a note)")
    ap.add_argument("--channels", nargs="+", default=list(KYMO_CHANNELS),
                    help="colour channels to show on the kymographs, e.g. --channels Red")
    a = ap.parse_args()
    KYMO_CHANNELS = tuple(c.capitalize() for c in a.channels)
    main(a.out, a.days, a.only, a.hide_heading)
