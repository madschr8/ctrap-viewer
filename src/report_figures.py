"""Figures for a per-tether data overview: kymographs with traces, FD curves and confocal scans.

Usage: python report_figures.py <tether folder> <output folder>
Writes one PNG per kymograph, one for the FD curves and one for the confocal scans.
"""

import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.ticker  # noqa: E402
import numpy as np  # noqa: E402

import kymo_io  # noqa: E402
from thumbnails import _composite  # noqa: E402

DPI = 150
LINE = "#257de0"
FD_COLORS = ["#257de0", "#ec4647", "#008a17", "#9c6ade", "#e08a25"]
KYMO_MIN, KYMO_MAX, KYMO_GAMMA = 0.0, 3.0, 1.0   # photon counts per pixel, as in the viewer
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
plt.rcParams.update({"font.size": 8, "axes.spines.top": False, "axes.spines.right": False})


def items_in(folder):
    out = []
    for p in sorted(Path(folder).glob("*.h5")):
        out += [it for it in kymo_io.list_items(str(p)) if it.group != "Marker"]
    return sorted(out, key=lambda it: it.start_ns)


def kymo_rgb(k, max_cols=1500):
    """RGB composite with fixed contrast (KYMO_MIN..KYMO_MAX counts per pixel, gamma), applied at full
    resolution like the viewer does, then averaged in time down to at most max_cols columns."""
    rgb = None
    for ch, a in k.images.items():
        x = np.clip((a.astype(float) - KYMO_MIN) / (KYMO_MAX - KYMO_MIN), 0, 1) ** (1 / KYMO_GAMMA)
        layer = x[..., None] * np.array(CH_RGB[ch])
        rgb = layer if rgb is None else rgb + layer
    rgb = np.clip(rgb, 0, 1)
    b = max(1, rgb.shape[1] // max_cols)
    n = (rgb.shape[1] // b) * b
    return rgb[:, :n].reshape(rgb.shape[0], n // b, b, 3).mean(axis=2), b


def kymo_figure(item, out):
    k = kymo_io.load_kymo(item.path, item.name)
    rgb, b = kymo_rgb(k)
    t0 = (k.line_start_ns[0] - k.start_ns) / 1e9
    t1 = t0 + rgb.shape[1] * b * k.line_time_s
    t_end = (k.stop_ns - k.start_ns) / 1e9
    traces = []
    for key, label, unit, small in TRACES:
        try:
            t, v = kymo_io.load_channel(item.path, key, k.start_ns, k.stop_ns, 3000)
            if len(t) > 0:
                traces.append(((np.asarray(t, float) - k.start_ns) / 1e9, np.asarray(v, float),
                               key, label, unit, small))
        except Exception:
            pass
    # start where the stage has stopped moving: its last logged position within the recording
    t_start = max([tr[0][-1] for tr in traces if tr[2] in STAGE and tr[0][-1] < t_end] + [0.0])
    ratios = [3.2] + [0.4 if tr[5] else 1 for tr in traces]
    fig, axes = plt.subplots(len(ratios), 1, sharex=True, figsize=(9, 0.9 * sum(ratios) + 0.6),
                             height_ratios=ratios, constrained_layout=True)
    axes = np.atleast_1d(axes)
    axes[0].imshow(rgb, aspect="auto", interpolation="nearest",
                   extent=(t0, t1, rgb.shape[0] * k.pixel_size_um, 0))
    axes[0].set_ylabel("Position (µm)")
    for ax, (t, v, key, label, unit, small) in zip(axes[1:], traces):
        if kymo_io.is_step(key):
            ax.plot(t, v, lw=0.8, color=LINE, drawstyle="steps-post")
        else:
            m = t >= t_start
            if key in STAGE:           # logged only while moving: it holds its last value
                t, v = np.append(t[m], [t_start, t_end]), np.append(v[m], [v[-1], v[-1]])
                order = np.argsort(t, kind="stable")
                t, v = t[order], v[order]
            else:
                t, v = t[m], v[m]
            ax.plot(t, v, lw=0.8, color=LINE)
        ax.set_ylabel(label + (f" ({unit})" if unit else ""))
        ax.grid(alpha=0.25)
        if small:
            ax.yaxis.set_major_locator(matplotlib.ticker.MaxNLocator(2))
            ax.tick_params(axis="y", labelsize=6)
            ax.margins(y=0.3)
            ax.yaxis.label.set_size(7)
            ax.set_ylabel(ax.get_ylabel(), rotation=0, ha="right", va="center")
            lo, hi = np.nanmin(v), np.nanmax(v)
            if hi - lo < 1e-9:         # constant: a small band around the value
                pad = max(abs(lo) * 0.05, 0.5)
                ax.set_ylim(lo - pad, hi + pad)
                ax.set_yticks([lo])
    fig.align_ylabels(axes)
    axes[-1].set_xlabel("Time since start of recording (s)")
    axes[-1].set_xlim(t_start, t_end)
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
