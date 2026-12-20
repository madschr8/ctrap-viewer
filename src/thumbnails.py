"""Small preview images of kymographs, scans and FD curves, cached on disk.

Kept free of Qt so it can run in worker processes (see overview.py).
"""

import hashlib
import os
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import numpy as np  # noqa: E402
from matplotlib.backends.backend_agg import FigureCanvasAgg  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap  # noqa: E402
from matplotlib import colormaps  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

import kymo_io  # noqa: E402

VERSION = 3
CACHE_DIR = Path.home() / ".cache" / "ctrap_viewer" / "thumbs"
SIZE_IN = (3.2, 2.3)
DPI = 100
CH_COLOR = {"Red": (1, 0, 0), "Green": (0, 1, 0), "Blue": (0.2, 0.5, 1)}
TIME_CMAP = LinearSegmentedColormap.from_list(
    "time_blues", colormaps["Blues"](np.linspace(0.3, 1.0, 256)))
LINE = "#257de0"


def cache_path(item):
    st = os.stat(item.path)
    h = hashlib.sha1(f"{VERSION}|{item.path}|{item.group}|{item.name}|{st.st_mtime_ns}|{st.st_size}"
                     .encode()).hexdigest()
    return CACHE_DIR / f"{h}.png"


def _composite(images, pct):
    """RGB composite with each channel scaled to its own percentile.

    A channel whose bright pixels are not clearly above its median (no real signal,
    only dark counts) is left out so the thumbnail is not dominated by noise.
    """
    shape = next(iter(images.values())).shape
    rgb = np.zeros(shape + (3,))
    for ch, a in images.items():
        a = a.astype(float)
        med, hi = np.percentile(a, [50, pct])
        if hi - med < 3 * np.sqrt(med + 1):
            continue
        rgb += np.clip((a - med) / (hi - med), 0, 1)[..., None] * np.array(CH_COLOR[ch])
    return np.clip(rgb, 0, 1)


def _style(ax):
    ax.tick_params(labelsize=6, length=2, pad=1)
    ax.xaxis.label.set_size(7)
    ax.yaxis.label.set_size(7)


def _bin_cols(a, max_cols):
    b = max(1, a.shape[1] // max_cols)
    n = (a.shape[1] // b) * b
    return a[:, :n].reshape(a.shape[0], n // b, b).sum(axis=2), b


def draw_kymo(fig, item):
    k = kymo_io.load_kymo(item.path, item.name)
    imgs = {}
    b = 1
    for c, a in k.images.items():
        imgs[c], b = _bin_cols(a, 600)
    rgb = _composite(imgs, 99.5)
    t0 = (k.line_start_ns[0] - k.start_ns) / 1e9
    t1 = t0 + rgb.shape[1] * b * k.line_time_s
    x1 = rgb.shape[0] * k.pixel_size_um
    has_force = False
    try:
        t, v = kymo_io.load_trace(item.path, kymo_io.DEFAULT_FORCE, k.start_ns, k.stop_ns, 1000)
        has_force = len(t) > 1
    except Exception:
        pass
    if has_force:
        ax, axf = fig.subplots(2, 1, sharex=True, height_ratios=[3, 1])
    else:
        ax, axf = fig.subplots(), None
    ax.imshow(rgb, aspect="auto", interpolation="nearest", extent=(t0, t1, x1, 0))
    ax.set_ylabel("µm")
    _style(ax)
    if axf is not None:
        axf.plot(t, v, lw=1, color=LINE)
        axf.set_ylabel("pN")
        axf.set_xlabel("Time (s)")
        axf.grid(alpha=0.25)
        _style(axf)
    else:
        ax.set_xlabel("Time (s)")


def draw_scan(fig, item):
    s = kymo_io.load_scan(item.path, item.name)
    imgs = {c: a.sum(axis=0) for c, a in s.images.items()}
    rgb = _composite(imgs, 99.0)
    ny, nx = rgb.shape[:2]
    ax = fig.subplots()
    ax.imshow(rgb, interpolation="nearest",
              extent=(0, nx * s.pixel_size_um[0], ny * s.pixel_size_um[1], 0))
    ax.set_xlabel(f"{s.axes[0]} (µm)")
    ax.set_ylabel(f"{s.axes[1]} (µm)")
    _style(ax)


def draw_fd(fig, item):
    fd = kymo_io.load_item_fd(item)
    ax = fig.subplots()
    d, F = fd.distance_um, fd.force_pN
    if len(d) and (item.group == "FD Curve" or np.ptp(d) > 0.5):
        ax.plot(d, F, lw=0.6, color="#9c9c9c", zorder=1)
        ax.scatter(d, F, c=fd.time_s, cmap=TIME_CMAP, s=4, linewidths=0, zorder=2)
        ax.set_xlabel("Distance (µm)")
    else:
        ax.plot(fd.time_s, F, lw=1, color=LINE)
        ax.set_xlabel("Time (s)")
    ax.set_ylabel("Force (pN)")
    ax.grid(alpha=0.25)
    _style(ax)


def render(item, out_path=None):
    """Render a thumbnail PNG for an Item; returns its path (cached)."""
    out = Path(out_path) if out_path else cache_path(item)
    if out.exists():
        return str(out)
    fig = Figure(figsize=SIZE_IN, dpi=DPI, constrained_layout=True)
    FigureCanvasAgg(fig)
    try:
        if item.group == "Kymograph":
            draw_kymo(fig, item)
        elif item.group == "Scan":
            draw_scan(fig, item)
        else:
            draw_fd(fig, item)
    except Exception as e:
        fig.clear()
        fig.text(0.5, 0.5, f"Could not render:\n{type(e).__name__}: {e}"[:200],
                 ha="center", va="center", fontsize=7, wrap=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(f".{os.getpid()}.tmp.png")
    fig.savefig(tmp, dpi=DPI)
    os.replace(tmp, out)
    return str(out)
