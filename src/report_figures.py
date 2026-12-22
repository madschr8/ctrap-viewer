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

DPI = 200
PAGE_W = 7.0          # inches: the text width of an A4 page with ~2 cm margins
POINTS = 500          # points per channel trace, block-averaged (as the viewer setting)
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
plt.rcParams.update({"font.size": 7, "axes.spines.top": False, "axes.spines.right": False})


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


def _load(item, key, start_ns, stop_ns, max_points):
    t, v = kymo_io.load_channel(item.path, key, start_ns, stop_ns, max_points)
    return np.asarray(t, float), np.asarray(v, float)


def kymo_figure(item, out):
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
    ratios = [2.6] + [0.4 if tr[5] else 1 for tr in traces]
    fig, axes = plt.subplots(len(ratios), 1, sharex=True, figsize=(PAGE_W, 7.4),
                             height_ratios=ratios, constrained_layout=True)
    axes = np.atleast_1d(axes)
    axes[0].imshow(rgb, aspect="auto", interpolation="nearest",
                   extent=(t0, t1, rgb.shape[0] * k.pixel_size_um, 0))
    axes[0].set_ylabel("Position (µm)")
    for ax, (t, v, key, label, unit, small) in zip(axes[1:], traces):
        ax.plot(t, v, lw=0.7, color=LINE, drawstyle="steps-post" if kymo_io.is_step(key) else "default")
        ax.set_ylabel(label + (f" ({unit})" if unit else ""))
        ax.grid(alpha=0.25)
        if small:
            ax.yaxis.set_major_locator(matplotlib.ticker.MaxNLocator(2))
            ax.tick_params(axis="y", labelsize=5.5)
            ax.margins(y=0.3)
            ax.set_ylabel(ax.get_ylabel(), rotation=0, ha="right", va="center", fontsize=6.5)
            lo, hi = np.nanmin(v), np.nanmax(v)
            if hi - lo < 1e-9:         # constant: a small band around the value
                pad = max(abs(lo) * 0.05, 0.5)
                ax.set_ylim(lo - pad, hi + pad)
                ax.set_yticks([lo])
    for ax in axes:                    # time labels under every panel
        ax.tick_params(axis="x", labelbottom=True, labelsize=6, pad=1.5)
    fig.align_ylabels(axes)
    axes[-1].set_xlabel("Time since start of recording (s)")
    axes[-1].set_xlim(t_start, t_end)
    fig.savefig(out, dpi=DPI)
    plt.close(fig)


def fd_scan_figure(fds, scans, out):
    """FD curves (left) and confocal scans (right, stacked) in one compact row."""
    fig = plt.figure(figsize=(PAGE_W, 2.5), constrained_layout=True)
    cols = [1, 1.9] if fds and scans else [1]
    gs = fig.add_gridspec(1, len(cols), width_ratios=cols)
    if fds:
        ax = fig.add_subplot(gs[0, 0])
        for it, col in zip(fds, FD_COLORS):
            fd = kymo_io.load_item_fd(it)
            ax.plot(fd.distance_um, fd.force_pN, ".", ms=1.5, color=col, label=it.name)
        ax.set_xlabel("Distance (µm)")
        ax.set_ylabel("Force 2x (pN)")
        ax.grid(alpha=0.25)
        ax.legend(frameon=False, markerscale=4, fontsize=6, loc="upper left")
        ax.set_title("FD curves", fontsize=7, loc="left")
    if scans:
        sub = gs[0, -1].subgridspec(len(scans), 1)
        for i, it in enumerate(scans):
            s = kymo_io.load_scan(it.path, it.name)
            ax = fig.add_subplot(sub[i, 0])
            rgb = _composite({c: a.sum(axis=0) for c, a in s.images.items()}, 99.0)
            ny, nx = rgb.shape[:2]
            ax.imshow(rgb, interpolation="nearest",
                      extent=(0, nx * s.pixel_size_um[0], ny * s.pixel_size_um[1], 0))
            ax.set_title(it.name, fontsize=7, loc="left")
            ax.set_ylabel(f"{s.axes[1]} (µm)")
            ax.tick_params(labelsize=6)
            if i == len(scans) - 1:
                ax.set_xlabel(f"{s.axes[0]} (µm)")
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
    scans = [it for it in items if it.group == "Scan"]
    if fds or scans:
        fd_scan_figure(fds, scans, out_dir / "fd_confocal.png")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
