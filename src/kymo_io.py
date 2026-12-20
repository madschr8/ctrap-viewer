"""Read kymographs, confocal scans and force-distance data from Lumicks Bluelake .h5 files.

Bluelake does not store a kymograph or scan as an image. It stores:
  * the raw photon-count streams (Photon count/Red, Green, Blue) sampled at a
    fixed rate (typically 78125 Hz), one uint32 count per sample,
  * an "Info wave" stream at the same rate that tells which sample belongs to
    which pixel:  0 = discard (mirror flyback/dead time), 1 = sample inside a
    pixel, 2 = last sample of a pixel (pixel boundary),
  * a JSON metadata blob under Kymograph/<name> or Scan/<name> with the scan geometry.

The image is rebuilt by summing the photon counts of every sample between two
pixel boundaries, then folding the pixel sequence into lines (kymograph) or
lines and frames (scan).

A file can contain several items (a "Marker" export can hold kymographs, scans and
FD curves at once); list_items() returns all of them.
"""

import json
import re
from dataclasses import dataclass, field

import h5py
import numpy as np

CHANNELS = ("Red", "Green", "Blue")
ITEM_GROUPS = ("Kymograph", "Scan", "FD Curve", "Marker")
AXIS_NAMES = {0: "x", 1: "y", 2: "z"}

DEFAULT_FORCE = "Force LF/Force 2x"
DEFAULT_DISTANCE = "Distance/Distance 1"


# --------------------------------------------------------------------------- items
@dataclass
class Item:
    path: str
    group: str        # "Kymograph", "Scan", "FD Curve" or "Marker"
    name: str
    start_ns: int
    stop_ns: int

    @property
    def key(self):
        return f"{self.path}::{self.group}/{self.name}"

    @property
    def duration_s(self):
        return (self.stop_ns - self.start_ns) / 1e9

    @property
    def tether(self):
        """Tether label parsed from the name, e.g. 'DNA 6.0, FD initial' -> '6'."""
        m = re.search(r"\bDNA\s*(\d+)(?:\.0+)?\b", self.name, re.I)
        return m.group(1) if m else None


def list_items(path):
    out = []
    with h5py.File(path, "r") as f:
        for g in ITEM_GROUPS:
            if g not in f:
                continue
            for name, ds in f[g].items():
                a = ds.attrs
                if "Start time (ns)" not in a:
                    continue
                out.append(Item(str(path), g, name, int(a["Start time (ns)"]),
                                int(a["Stop time (ns)"])))
    return out


def list_kymos(path):
    with h5py.File(path, "r") as f:
        return list(f["Kymograph"].keys()) if "Kymograph" in f else []


def _read_meta(ds):
    raw = ds[()]
    return json.loads(raw.decode() if isinstance(raw, bytes) else raw)


# --------------------------------------------------------------------------- raw data
def _channel_slice(dset, start_ns, stop_ns):
    """Return the samples of a continuous channel within [start_ns, stop_ns)."""
    t0 = int(dset.attrs["Start time (ns)"])
    rate = float(dset.attrs["Sample rate (Hz)"])
    i0 = max(0, int(round((start_ns - t0) * rate / 1e9)))
    i1 = min(dset.shape[0], int(round((stop_ns - t0) * rate / 1e9)))
    return dset[i0:i1], t0 + i0 * 1e9 / rate, rate


def _pixel_sums(f, start_ns, stop_ns, px_per_block):
    """Sum photon counts per pixel using the Info wave.

    Returns (counts: channel -> 1D array of n_blocks*px_per_block pixel sums,
             starts: sample index of every pixel's first sample,
             keep: bool mask of non-discarded samples, t_first_ns, rate).
    Only whole blocks (lines for a kymo, frames for a scan) are kept.
    """
    infowave, t_first, rate = _channel_slice(f["Info wave/Info wave"], start_ns, stop_ns)
    ends = np.flatnonzero(infowave == 2)
    n_blocks = len(ends) // px_per_block
    if n_blocks == 0:
        raise ValueError("The file does not contain one complete line/frame of this item.")
    ends = ends[: n_blocks * px_per_block]
    starts = np.r_[0, ends[:-1] + 1]
    keep = infowave != 0
    counts = {}
    for ch in CHANNELS:
        key = f"Photon count/{ch}"
        if key not in f:
            continue
        c, _, _ = _channel_slice(f[key], start_ns, stop_ns)
        c = c.astype(np.uint32, copy=False)
        c[~keep] = 0
        counts[ch] = np.add.reduceat(c, starts)[: n_blocks * px_per_block]
    return counts, starts, ends, keep, t_first, rate


# --------------------------------------------------------------------------- kymograph
@dataclass
class Kymo:
    name: str
    images: dict            # channel -> 2D uint array, shape (pixels, lines)
    pixel_size_um: float
    line_time_s: float
    pixel_time_s: float
    start_ns: int
    stop_ns: int
    line_start_ns: np.ndarray  # timestamp of the first pixel sample of each line
    metadata: dict = field(default_factory=dict)

    @property
    def num_pixels(self):
        return next(iter(self.images.values())).shape[0]

    @property
    def num_lines(self):
        return next(iter(self.images.values())).shape[1]


def load_kymo(path, name=None):
    with h5py.File(path, "r") as f:
        if name is None:
            name = list(f["Kymograph"].keys())[0]
        ds = f["Kymograph"][name]
        meta = _read_meta(ds)
        start_ns = int(ds.attrs["Start time (ns)"])
        stop_ns = int(ds.attrs["Stop time (ns)"])

        axis = meta["value0"]["scan volume"]["scan axes"][0]
        n_px = int(axis["num of pixels"])
        pixel_size_um = float(axis["pixel size (nm)"]) / 1000.0

        counts, starts, ends, keep, t_first, rate = _pixel_sums(f, start_ns, stop_ns, n_px)
        n_lines = len(ends) // n_px
        images = {ch: px.reshape(n_lines, n_px).T for ch, px in counts.items()}  # (position, time)

    # first non-discarded sample of each line (skips the flyback / lead-in)
    valid = np.flatnonzero(keep)
    line_first = valid[np.minimum(np.searchsorted(valid, starts[::n_px]), len(valid) - 1)]
    line_start_ns = (t_first + line_first * 1e9 / rate).astype(np.int64)
    line_time_s = float(np.median(np.diff(line_first))) / rate if n_lines > 1 else 0.0
    pixel_time_s = float(np.median(np.diff(ends[:n_px]))) / rate

    return Kymo(name, images, pixel_size_um, line_time_s, pixel_time_s,
                start_ns, stop_ns, line_start_ns, meta)


# --------------------------------------------------------------------------- confocal scan
@dataclass
class Scan:
    name: str
    images: dict            # channel -> 3D uint array, shape (frames, slow, fast)
    axes: list              # [fast axis name, slow axis name], e.g. ["x", "y"]
    pixel_size_um: list     # [fast, slow]
    pixel_time_s: float
    frame_start_ns: np.ndarray
    frame_time_s: float
    start_ns: int
    stop_ns: int
    center_um: dict
    metadata: dict = field(default_factory=dict)

    @property
    def num_frames(self):
        return next(iter(self.images.values())).shape[0]

    @property
    def shape(self):
        return next(iter(self.images.values())).shape[1:]


def load_scan(path, name=None):
    with h5py.File(path, "r") as f:
        if name is None:
            name = list(f["Scan"].keys())[0]
        ds = f["Scan"][name]
        meta = _read_meta(ds)
        start_ns = int(ds.attrs["Start time (ns)"])
        stop_ns = int(ds.attrs["Stop time (ns)"])
        vol = meta["value0"]["scan volume"]
        ax = vol["scan axes"]
        if len(ax) < 2:
            raise ValueError("Scan has fewer than two axes.")
        nfast, nslow = int(ax[0]["num of pixels"]), int(ax[1]["num of pixels"])
        per_frame = nfast * nslow
        counts, starts, ends, keep, t_first, rate = _pixel_sums(f, start_ns, stop_ns, per_frame)
        n_frames = len(ends) // per_frame
        images = {ch: px.reshape(n_frames, nslow, nfast) for ch, px in counts.items()}

    valid = np.flatnonzero(keep)
    frame_first = valid[np.minimum(np.searchsorted(valid, starts[::per_frame]), len(valid) - 1)]
    frame_start_ns = (t_first + frame_first * 1e9 / rate).astype(np.int64)
    frame_time_s = ((ends[per_frame - 1] - frame_first[0]) / rate)
    pixel_time_s = float(np.median(np.diff(ends[:nfast]))) / rate
    return Scan(name, images,
                [AXIS_NAMES.get(int(a["axis"]), "?") for a in ax[:2]],
                [float(a["pixel size (nm)"]) / 1000.0 for a in ax[:2]],
                pixel_time_s, frame_start_ns, float(frame_time_s), start_ns, stop_ns,
                vol.get("center point (um)", {}), meta)


# --------------------------------------------------------------------------- force / distance
def list_traces(path):
    """Force/distance channels that can be plotted (all groups with time traces)."""
    out = []
    with h5py.File(path, "r") as f:
        for grp in ("Force LF", "Force HF", "Distance", "Bead position", "Trap position"):
            if grp in f:
                out += [f"{grp}/{k}" for k in f[grp].keys()
                        if f[grp][k].shape and f[grp][k].shape[0] > 1]
    return out


def list_fd_channels(path):
    """(force channels, distance channels) usable for an FD curve."""
    with h5py.File(path, "r") as f:
        force = [f"Force LF/{k}" for k in f["Force LF"].keys()] if "Force LF" in f else []
        dist = [f"Distance/{k}" for k in f["Distance"].keys()] if "Distance" in f else []
    return force, dist


def _timeseries(f, key, start_ns, stop_ns):
    d = f[key]
    if d.attrs.get("Kind") == "Continuous" or d.dtype.names is None:
        v, t0, rate = _channel_slice(d, start_ns, stop_ns)
        t = t0 + np.arange(len(v)) * 1e9 / rate
        return t.astype(np.float64), np.asarray(v, dtype=np.float64)
    arr = d[:]
    m = (arr["Timestamp"] >= start_ns) & (arr["Timestamp"] < stop_ns)
    return arr["Timestamp"][m].astype(np.float64), arr["Value"][m].astype(np.float64)


def load_trace(path, key, start_ns, stop_ns, max_points=5000):
    """Return (time_s relative to start_ns, values) for a channel, downsampled."""
    with h5py.File(path, "r") as f:
        t, v = _timeseries(f, key, start_ns, stop_ns)
    t = (t - start_ns) / 1e9
    if len(v) > max_points:
        b = len(v) // max_points
        n = b * (len(v) // b)
        v = v[:n].reshape(-1, b).mean(1)
        t = t[:n].reshape(-1, b).mean(1)
    return t, v


@dataclass
class FD:
    name: str
    time_s: np.ndarray      # relative to start_ns
    distance_um: np.ndarray
    force_pN: np.ndarray
    force_key: str
    distance_key: str
    start_ns: int
    stop_ns: int


def load_fd(path, start_ns, stop_ns, name="", force_key=DEFAULT_FORCE, distance_key=DEFAULT_DISTANCE):
    """Force and distance over [start_ns, stop_ns), force interpolated onto distance timestamps."""
    with h5py.File(path, "r") as f:
        td, d = _timeseries(f, distance_key, start_ns, stop_ns)
        tf, F = _timeseries(f, force_key, start_ns, stop_ns)
    if len(tf) != len(td) or not np.array_equal(tf, td):
        F = np.interp(td, tf, F) if len(tf) > 1 else np.full_like(d, np.nan)
    return FD(name, (td - start_ns) / 1e9, d, F, force_key, distance_key, start_ns, stop_ns)


def load_item_fd(item, force_key=DEFAULT_FORCE, distance_key=DEFAULT_DISTANCE):
    return load_fd(item.path, item.start_ns, item.stop_ns, item.name, force_key, distance_key)


def calibration(path):
    """Latest force calibration as {channel: {param: value}} (stiffness etc.)."""
    out = {}
    with h5py.File(path, "r") as f:
        if "Calibration" not in f:
            return out
        for k in f["Calibration"]:
            g = f["Calibration"][k]
            if "JSON" not in g:
                continue
            try:
                outer = _read_meta(g["JSON"])
                inner = json.loads(outer["payload"])
                for entry in inner.get("value0", []):
                    res = dict(entry.get("parameters", {}))
                    res.update(entry.get("results", {}))
                    out[entry.get("channel_name", "?")] = res
            except Exception:
                continue
    return out


def describe(path):
    """Human readable overview of what is in a Bluelake file."""
    lines = []
    with h5py.File(path, "r") as f:
        for k, v in f.attrs.items():
            lines.append(f"{k}: {v}")
        lines.append("")

        def visit(name, obj):
            if isinstance(obj, h5py.Dataset):
                kind = obj.attrs.get("Kind", "")
                extra = ""
                if "Sample rate (Hz)" in obj.attrs:
                    extra = f", {obj.attrs['Sample rate (Hz)']:g} Hz"
                lines.append(f"{name}  [{kind}] shape={obj.shape} dtype={obj.dtype}{extra}")
        f.visititems(visit)
    return "\n".join(lines)


# --------------------------------------------------------------------------- whole-file summary
UNITS = {"Force HF": "pN", "Force LF": "pN", "Distance": "µm", "Bead position": "µm",
         "Trap position": "µm", "Bead diameter": "µm", "Photon count": "photons"}
MAIN_GROUPS = ("Force HF", "Force LF", "Distance", "Photon count", "Trap position", "Bead position")
HIDDEN_GROUPS = ("Info wave",)
ITEMLIKE_GROUPS = ITEM_GROUPS + ("Note", "Calibration", "Point Scan", "Piezo Calibration")


@dataclass
class Channel:
    group: str
    name: str
    kind: str              # "Continuous" or "TimeSeries"
    n: int
    start_ns: int
    stop_ns: int
    rate_hz: float = 0.0   # sample rate for continuous data
    value: float = None    # the value, for channels with a single sample

    @property
    def key(self):
        return f"{self.group}/{self.name}"

    @property
    def unit(self):
        return UNITS.get(self.group, "")

    @property
    def duration_s(self):
        return (self.stop_ns - self.start_ns) / 1e9

    def describe(self):
        if self.kind == "Continuous":
            r = f"{self.rate_hz / 1000:.0f} kHz" if self.rate_hz >= 1000 else f"{self.rate_hz:g} Hz"
            return f"{r} · {self.duration_s:.0f} s"
        if is_step(self.key):
            return f"constant {self.value:.4g}" if self.n == 1 else f"{self.n} values (steps)"
        if self.duration_s > 0 and self.n > 1:
            return f"~{(self.n - 1) / self.duration_s:.0f} Hz · {self.n} pts"
        return f"{self.n} pts"


@dataclass
class Calibration:
    name: str
    time_ns: int
    channels: dict        # channel name -> {parameter: value}


@dataclass
class FileSummary:
    path: str
    meta: dict
    items: list
    notes: list           # [(name, text, time_ns)]
    channels: list        # Channel, traces with > 1 sample
    settings: list        # Channel with a single sample (value set once)
    calibrations: list
    other_groups: list    # groups present but not shown (e.g. Point Scan)
    start_ns: int
    stop_ns: int

    @property
    def duration_s(self):
        return (self.stop_ns - self.start_ns) / 1e9


def _decode(v):
    if isinstance(v, bytes):
        v = v.decode(errors="replace")
    return v


def summarize(path):
    """Everything in a file, simplified: measurements, channels, settings, calibrations."""
    items = list_items(path)
    notes, channels, settings, cals, other = [], [], [], [], []
    with h5py.File(path, "r") as f:
        meta = {k: _decode(v) for k, v in f.attrs.items()}
        for g in f:
            grp = f[g]
            if g == "Note":
                for k, ds in grp.items():
                    txt = _decode(ds[()])
                    try:
                        j = json.loads(txt)
                        txt = j.get("Note text", j.get("text", txt)) if isinstance(j, dict) else txt
                    except Exception:
                        pass
                    notes.append((k, str(txt), int(ds.attrs.get("Start time (ns)", 0))))
                continue
            if g == "Calibration":
                for k, cg in grp.items():
                    try:
                        payload = json.loads(_read_meta(cg["JSON"])["payload"])
                        chans = {}
                        for e in payload.get("value0", []):
                            d = dict(e.get("parameters", {}))
                            d.update(e.get("results", {}))
                            chans[e.get("channel_name", "?")] = d
                        cals.append(Calibration(k, int(cg.attrs.get("Timestamp (ns)", 0)), chans))
                    except Exception:
                        continue
                continue
            if g in ITEMLIKE_GROUPS or g in HIDDEN_GROUPS or not isinstance(grp, h5py.Group):
                if g not in ITEM_GROUPS and g not in HIDDEN_GROUPS and len(grp):
                    other.append(g)
                continue
            for k, ds in grp.items():
                if not isinstance(ds, h5py.Dataset) or not ds.shape:
                    continue
                a = ds.attrs
                kind = a.get("Kind", "Continuous" if ds.dtype.names is None else "TimeSeries")
                kind = _decode(kind)
                n = ds.shape[0]
                if n == 0:
                    continue
                if kind == "Continuous":
                    rate = float(a.get("Sample rate (Hz)", 0))
                    t0 = int(a.get("Start time (ns)", 0))
                    t1 = int(a.get("Stop time (ns)", t0 + n * 1e9 / max(rate, 1)))
                    ch = Channel(g, k, "Continuous", n, t0, t1, rate)
                else:
                    ts = ds["Timestamp"]
                    t0, t1 = int(ts[0]), int(ts[-1])
                    ch = Channel(g, k, "TimeSeries", n, t0, t1)
                    if n == 1:
                        ch.value = float(ds["Value"][0])
                if n == 1:
                    settings.append(ch)
                if n > 1 or is_step(ch.key):   # laser powers can be plotted even with one value
                    channels.append(ch)
    cals.sort(key=lambda c: c.time_ns)
    # time zero = start of the recording (continuous data and measurements); sparse channels such
    # as power settings can carry values logged long before the recording started
    spans = [(c.start_ns, c.stop_ns) for c in channels if c.kind == "Continuous"]
    spans += [(i.start_ns, i.stop_ns) for i in items]
    if not spans:   # step channels are left out: their values can be logged long before
        spans = [(c.start_ns, c.stop_ns) for c in channels if not is_step(c.key)]
    t0 = min((s for s, _ in spans), default=0)
    t1 = max((e for _, e in spans), default=0)
    return FileSummary(str(path), meta, items, notes, channels, settings, cals, other, t0, t1)


# channels that log a setting only when it changes: the value holds until the next point
STEP_GROUPS = ("Confocal diagnostics",)


def is_step(key):
    return key.split("/", 1)[0] in STEP_GROUPS


def _load_steps(d, start_ns, stop_ns):
    """Points of a setting-like channel as a step function over [start_ns, stop_ns].

    The value logged last before start_ns is the one in effect at start_ns (it is often logged
    long before the recording started), and the last value holds until stop_ns. No averaging:
    the points are sparse, and an average would invent values that were never set."""
    arr = d[:]
    ts, vs = arr["Timestamp"].astype(float), arr["Value"].astype(float)
    i0 = max(np.searchsorted(ts, start_ns, side="right") - 1, 0)   # in effect at start
    i1 = np.searchsorted(ts, stop_ns, side="right")
    t, v = ts[i0:i1].copy(), vs[i0:i1].copy()
    if len(t) == 0:                       # first point after the window: nothing set yet
        return t, v
    t[0] = max(t[0], start_ns)
    return np.append(t, max(stop_ns, t[-1])), np.append(v, v[-1])


def load_channel(path, key, start_ns, stop_ns, max_points=4000):
    """(time_ns array, values) of a channel over a time range, reduced to ≤ max_points.

    Continuous data is averaged in blocks (photon counts are summed per block and
    converted to a count rate in photons per second).
    """
    with h5py.File(path, "r") as f:
        d = f[key]
        if d.dtype.names is None:
            v, t_first, rate = _channel_slice(d, start_ns, stop_ns)
            b = max(1, int(np.ceil(len(v) / max_points)))
            n = (len(v) // b) * b
            photons = key.startswith("Photon count")
            blocks = v[:n].reshape(-1, b)
            v = blocks.sum(1) * (rate / b) if photons else blocks.mean(1)
            t = t_first + (np.arange(len(v)) * b + b / 2) * 1e9 / rate
            return t, np.asarray(v, dtype=float)
        if is_step(key):
            return _load_steps(d, start_ns, stop_ns)
        arr = d[:]
        m = (arr["Timestamp"] >= start_ns) & (arr["Timestamp"] <= stop_ns)
        t, v = arr["Timestamp"][m].astype(float), arr["Value"][m].astype(float)
        if len(v) > max_points:     # block means, like the continuous channels
            b = int(np.ceil(len(v) / max_points))
            n = (len(v) // b) * b
            t, v = t[:n].reshape(-1, b).mean(1), v[:n].reshape(-1, b).mean(1)
        return t, v
