"""Figures for a per-tether data overview: kymographs with traces, FD curves and confocal scans.

Usage: python report_figures.py <tether folder> <output folder>
Writes one PNG per kymograph, one for the FD curves and one for the confocal scans.
"""

import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

import kymo_io  # noqa: E402
from thumbnails import _bin_cols, _composite  # noqa: E402

DPI = 150
LINE = "#257de0"
FD_COLORS = ["#257de0", "#ec4647", "#008a17", "#9c6ade", "#e08a25"]
TRACES = [  # (channel, label, unit)
    (kymo_io.DEFAULT_FORCE, "Force 2x", "pN"),
    (kymo_io.DEFAULT_DISTANCE, "Distance", "µm"),
    ("Diagnostics/Microstage position X", "Stage X", ""),
    ("Diagnostics/Microstage position Y", "Stage Y", ""),
]
plt.rcParams.update({"font.size": 8, "axes.spines.top": False, "axes.spines.right": False})


def items_in(folder):
    out = []
    for p in sorted(Path(folder).glob("*.h5")):
        out += [it for it in kymo_io.list_items(str(p)) if it.group != "Marker"]
    return sorted(out, key=lambda it: it.start_ns)


def kymo_figure(item, out):
    k = kymo_io.load_kymo(item.path, item.name)
    imgs, b = {}, 1
    for c, a in k.images.items():
        imgs[c], b = _bin_cols(a, 1500)
    rgb = _composite(imgs, 99.5)
    t0 = (k.line_start_ns[0] - k.start_ns) / 1e9
    t1 = t0 + rgb.shape[1] * b * k.line_time_s
    traces = []
    for key, label, unit in TRACES:
        try:
            t, v = kymo_io.load_channel(item.path, key, k.start_ns, k.stop_ns, 3000)
            if len(t) > 1:
                traces.append(((np.asarray(t) - k.start_ns) / 1e9, v, label, unit))
        except Exception:
            pass
    fig, axes = plt.subplots(1 + len(traces), 1, sharex=True, figsize=(9, 3 + 0.9 * len(traces)),
                             height_ratios=[3.2] + [1] * len(traces), constrained_layout=True)
    axes = np.atleast_1d(axes)
    axes[0].imshow(rgb, aspect="auto", interpolation="nearest",
                   extent=(t0, t1, rgb.shape[0] * k.pixel_size_um, 0))
    axes[0].set_ylabel("Position (µm)")
    t_end = (k.stop_ns - k.start_ns) / 1e9
    for ax, (t, v, label, unit) in zip(axes[1:], traces):
        ax.plot(t, v, lw=0.8, color=LINE)
        if t[-1] < 0.95 * t_end:      # logged only while it changed (the stage): it holds its last value
            ax.plot([t[-1], t_end], [v[-1], v[-1]], lw=0.8, color=LINE, ls=":")
        ax.set_ylabel(label + (f" ({unit})" if unit else ""))
        ax.grid(alpha=0.25)
    fig.align_ylabels(axes)
    axes[-1].set_xlabel("Time (s)")
    axes[-1].set_xlim(0, (k.stop_ns - k.start_ns) / 1e9)
    fig.savefig(out, dpi=DPI)
    plt.close(fig)


def fd_figure(items, out):
    fig, ax = plt.subplots(figsize=(6, 4), constrained_layout=True)
    for it, col in zip(items, FD_COLORS):
        fd = kymo_io.load_item_fd(it)
        ax.plot(fd.distance_um, fd.force_pN, ".", ms=2, color=col, label=it.name)
    ax.set_xlabel("Distance (µm)")
    ax.set_ylabel("Force 2x (pN)")
    ax.grid(alpha=0.25)
    ax.legend(frameon=False, markerscale=4)
    fig.savefig(out, dpi=DPI)
    plt.close(fig)


def scan_figure(items, out):
    scans = [kymo_io.load_scan(it.path, it.name) for it in items]
    s0 = scans[0]
    aspect = (s0.shape[0] * s0.pixel_size_um[1]) / (s0.shape[1] * s0.pixel_size_um[0])
    fig, axes = plt.subplots(len(items), 1, figsize=(7, len(items) * (7 * aspect + 0.9)),
                             constrained_layout=True, squeeze=False)
    for ax, it, s in zip(axes[:, 0], items, scans):
        rgb = _composite({c: a.sum(axis=0) for c, a in s.images.items()}, 99.0)
        ny, nx = rgb.shape[:2]
        ax.imshow(rgb, interpolation="nearest",
                  extent=(0, nx * s.pixel_size_um[0], ny * s.pixel_size_um[1], 0))
        ax.set_title(it.name, fontsize=8)
        ax.set_xlabel(f"{s.axes[0]} (µm)")
        ax.set_ylabel(f"{s.axes[1]} (µm)")
    fig.savefig(out, dpi=DPI)
    plt.close(fig)


def main(folder, out_dir):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    items = items_in(folder)
    for it in items:
        print(f"{it.group:10s} {it.name}  ({it.duration_s:.1f} s)")
    for i, it in enumerate([it for it in items if it.group == "Kymograph"], 1):
        kymo_figure(it, out_dir / f"kymo_{i}.png")
    fds = [it for it in items if it.group == "FD Curve"]
    if fds:
        fd_figure(fds, out_dir / "fd.png")
    scans = [it for it in items if it.group == "Scan"]
    if scans:
        scan_figure(scans, out_dir / "confocal.png")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
