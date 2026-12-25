"""Manually marked event tracks on a kymograph.

You click a few points along an event; the path between them is the *guide*. For every line
(time point) between the first and the last click the track is then

  1. refined:   the event's centre is found near the guide in the raw photon counts
                (centroid or Gaussian fit),
  2. given a spatial range: the pixels that belong to the event on that line
                (fixed width, ± k·σ of the event's mean profile, or a threshold on the profile),
  3. measured:  photons inside the range minus the background (local bands next to the range).

From the refined positions the MSD is computed and fitted with MSD(τ) = 2Dτ + 2σ².
Everything is computed on the raw counts C[p, t] (no binning, blur or background from the
display), so the numbers do not depend on how the kymograph is shown.

Tracks are stored next to the data as  <name>.tracks.json  (the .h5 is never changed);
only the clicks and the settings are stored, the results are recomputed when loaded.
Next to it, <name>.tracks.csv holds the raw tracking per line (centre, Gaussian fit, range) and
the settings, for analysis elsewhere (see notebooks/track_analysis_example.ipynb).

A two-colour event (one molecule with a red and a green fluorophore) is two tracks, one per
channel, with the same event number and normally the same clicks, so the same time window.
"""

import json
import os
import shutil
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

import numpy as np
from scipy.ndimage import gaussian_filter1d, median_filter, uniform_filter1d
from scipy.optimize import curve_fit

REFINE = ["Gaussian fit", "Centroid", "None (use clicks)"]
RANGE = ["Fixed width", "± k·σ of profile", "Threshold"]
BACKGROUND = ["Local bands", "Marked region", "None"]
LABELS = ["single", "condensate", "other"]
PAIR = ("Red", "Green")           # channels of a two-colour event

FALLBACK_DIR = Path.home() / "C-Trap notes"
FORMAT = "ctrap_viewer tracks 1"


@dataclass
class TrackParams:
    channel: str = ""             # "" = the channel with the most photons
    refine: str = REFINE[0]
    refine_px: int = 3            # refinement window: guide ± refine_px pixels
    refine_lines: int = 0         # sum ± this many lines before refining (0 = single line)
    range_mode: str = RANGE[1]    # ± k·σ of profile (the user's standard)
    half_width_um: float = 0.3    # Fixed width: centre ± this
    k_sigma: float = 3.0          # ± k·σ
    threshold: float = 0.5        # Threshold: fraction of (peak − base)
    edge_lines: int = 2           # Threshold: median of the edges over ± this many lines
    bg_mode: str = BACKGROUND[1]  # Marked region (the user's standard); tracks keep their saved mode
    bg_gap_px: int = 2
    bg_width_px: int = 5
    bg_lines: int = 10            # background averaged over ± this many lines
    msd_fit_lags: int = 4

    @classmethod
    def from_dict(cls, d):
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


@dataclass(eq=False)              # two tracks are the same only if they are the same object
class Track:
    clicks: list                  # [[t_s, x_um], ...], sorted by time
    params: TrackParams
    label: str = "single"
    id: int = 0
    event: int = 0                # tracks with the same number belong to one event; 0 = not numbered yet
    result: object = field(default=None, repr=False, compare=False)

    def to_dict(self):
        return {"id": self.id, "event": self.event, "label": self.label, "clicks": [list(map(float, c)) for c in self.clicks],
                "params": asdict(self.params)}

    @classmethod
    def from_dict(cls, d):
        return cls(clicks=[list(c) for c in d["clicks"]], params=TrackParams.from_dict(d.get("params", {})),
                   label=d.get("label", "single"), id=int(d.get("id", 0)),
                   event=int(d.get("event", 0)))


@dataclass
class TrackResult:
    lines: np.ndarray        # line indices
    t: np.ndarray            # line centre times (s), same axis as the kymograph plot
    guide: np.ndarray        # guide position (px, float; pixel p has its centre at p)
    centre: np.ndarray       # refined centre (px); NaN where refinement failed
    lo: np.ndarray           # first pixel in the range (int)
    hi: np.ndarray           # last pixel in the range (int)
    raw_sum: np.ndarray      # photons inside the range
    bg_per_px: np.ndarray    # background photons per pixel
    intensity: np.ndarray    # raw_sum − n_px · bg_per_px
    sigma_px: float          # σ of the mean profile (px), NaN if the fit failed
    profile_d: np.ndarray    # offsets (px) of the mean profile
    profile: np.ndarray      # mean raw profile aligned on the centre
    profile_bg: float        # mean background per pixel (for the profile plot)
    lag_s: np.ndarray
    msd: np.ndarray          # µm²
    msd_n: np.ndarray        # number of pairs per lag
    D: float                 # µm²/s
    offset: float            # µm² (= 2σ_loc²)
    fit_lags: int
    censored_start: bool
    censored_end: bool
    pixel_um: float
    line_s: float
    warnings: list
    bg_sem: float = 0.0      # standard error of bg_per_px (Marked region), photons/px/line
    fit: np.ndarray = None   # (n, 3): Gaussian amplitude a, σ s (px), baseline b per line; NaN if none
    csv_cache: tuple = field(default=None, repr=False)   # see _csv_text

    @property
    def n_px(self):
        return self.hi - self.lo + 1

    @property
    def duration_s(self):
        return len(self.lines) * self.line_s

    @property
    def position_um(self):
        return (self.centre + 0.5) * self.pixel_um

    @property
    def sigma_loc_um(self):
        return float(np.sqrt(self.offset / 2)) if np.isfinite(self.offset) and self.offset > 0 else 0.0

    @property
    def refined_ok(self):
        return int(np.isfinite(self.centre).sum())


# --------------------------------------------------------------------------- two-colour events
def renumber(tracks):
    """Number the tracks 1, 2, 3 … in list order, and the events in order of their first track.

    Tracks sharing an event number keep sharing one; event 0 (new, unlinked or from a file saved
    before events existed) becomes an event of its own."""
    events = {}
    for i, t in enumerate(tracks, 1):
        t.id = i
        t.event = events.setdefault(t.event if t.event > 0 else ("own", i), len(events) + 1)


def partner(track, tracks):
    """The other part of a two-colour event, or None."""
    return next((t for t in tracks if t is not track and t.event == track.event and t.event > 0), None)


# --------------------------------------------------------------------------- geometry
def kymo_time_origin(kymo):
    """Time (s, from the kymograph start) of the left edge of line 0, as in the plot."""
    return (int(kymo.line_start_ns[0]) - kymo.start_ns) / 1e9


def to_index(kymo, t_s, x_um):
    """Plot coordinates -> (line index, pixel index) as floats; pixel/line centres at integers."""
    li = (np.asarray(t_s, float) - kymo_time_origin(kymo)) / kymo.line_time_s - 0.5
    px = np.asarray(x_um, float) / kymo.pixel_size_um - 0.5
    return li, px


def line_time(kymo, lines):
    return kymo_time_origin(kymo) + (np.asarray(lines) + 0.5) * kymo.line_time_s


def px_to_um(kymo, px):
    return (np.asarray(px, float) + 0.5) * kymo.pixel_size_um


def channel_image(kymo, channel, l0=0, l1=None):
    """C[p, t] of a channel (or of all channels added) for the lines l0 … l1 − 1."""
    if channel == "Sum" or channel not in kymo.images:
        return sum(im[:, l0:l1].astype(np.float64) for im in kymo.images.values())
    return kymo.images[channel][:, l0:l1].astype(np.float64)


def default_channel(kymo):
    """The channel with the most photons."""
    return max(kymo.images, key=lambda c: int(kymo.images[c].sum()))


# --------------------------------------------------------------------------- fitting helpers
def _gauss(x, a, mu, s, b):
    return a * np.exp(-0.5 * ((x - mu) / s) ** 2) + b


def _gauss_fit(prof, x, mu0, s_max):
    if prof.max() <= prof.min():
        return np.nan, np.nan
    b0 = float(np.median(prof))
    a0 = max(float(prof.max()) - b0, 1e-3)
    try:
        p, _ = curve_fit(_gauss, x, prof, p0=[a0, mu0, min(1.5, s_max), b0],
                         bounds=([0, x[0], 0.3, 0], [np.inf, x[-1], s_max, np.inf]), maxfev=2000)
    except (RuntimeError, ValueError):
        return np.nan, np.nan
    a, mu, s, _ = p
    # a fit that ends on the window edge did not find a peak
    if not (x[0] + 0.25 < mu < x[-1] - 0.25):
        return np.nan, np.nan
    return float(mu), float(s)


def _windows(S, centres, r):
    """Pixel windows of fixed length 2r+1 around each line's centre (shifted to stay inside).

    S: (pixels, n). Returns X, Y of shape (n, 2r+1): pixel indices and values."""
    P, n = S.shape
    w = min(2 * r + 1, P)
    c = np.where(np.isfinite(centres), centres, P / 2)
    start = np.clip(np.round(c).astype(int) - r, 0, P - w)
    X = start[:, None] + np.arange(w)[None, :]
    Y = S[X, np.arange(n)[:, None]]
    return X.astype(float), Y


def _centroids(Y, X):
    """Intensity-weighted centre per row after subtracting the row median; NaN if no signal."""
    W = np.clip(Y - np.median(Y, axis=1, keepdims=True), 0, None)
    tot = W.sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(tot > 0, (W * X).sum(axis=1) / tot, np.nan)


def _gauss_fit_batch(Y, X, mu0, s_max, iters=40):
    """Least-squares fit of a·exp(−(x−μ)²/2s²) + b to every row of Y at once (Levenberg–Marquardt).

    Returns (μ, s, a, b) per row; NaN where there is no peak or μ ends on the window edge."""
    n, w = Y.shape
    b = np.median(Y, axis=1)
    a = np.maximum(Y.max(axis=1) - b, 1e-3)
    mu = np.where(np.isfinite(mu0), mu0, X.mean(axis=1))
    s = np.full(n, min(1.5, s_max))
    lam = np.full(n, 1e-2)

    def resid(a, mu, s, b):
        e = np.exp(-0.5 * ((X - mu[:, None]) / s[:, None]) ** 2)
        return a[:, None] * e + b[:, None] - Y, e

    r, e = resid(a, mu, s, b)
    cost = (r ** 2).sum(axis=1)
    lo_x, hi_x = X[:, 0], X[:, -1]
    for _ in range(iters):
        dx = X - mu[:, None]
        J = np.stack([e, a[:, None] * e * dx / s[:, None] ** 2,
                      a[:, None] * e * dx ** 2 / s[:, None] ** 3, np.ones_like(e)], axis=2)  # (n, w, 4)
        JtJ = np.einsum("nwi,nwj->nij", J, J)
        Jtr = np.einsum("nwi,nw->ni", J, r)
        A = JtJ + lam[:, None, None] * (np.eye(4)[None] * np.diagonal(JtJ, axis1=1, axis2=2)[:, :, None]
                                         + 1e-9 * np.eye(4)[None])
        try:
            step = np.linalg.solve(A, -Jtr[..., None])[..., 0]
        except np.linalg.LinAlgError:
            break
        a2 = np.maximum(a + step[:, 0], 0)
        mu2 = np.clip(mu + step[:, 1], lo_x, hi_x)
        s2 = np.clip(s + step[:, 2], 0.3, s_max)
        b2 = np.maximum(b + step[:, 3], 0)
        r2, e2 = resid(a2, mu2, s2, b2)
        cost2 = (r2 ** 2).sum(axis=1)
        better = cost2 < cost
        a, mu, s, b = (np.where(better, new, old) for new, old in ((a2, a), (mu2, mu), (s2, s), (b2, b)))
        r = np.where(better[:, None], r2, r)
        e = np.where(better[:, None], e2, e)
        cost = np.where(better, cost2, cost)
        lam = np.where(better, lam / 3, lam * 4)
    bad = (a <= 1e-6) | (mu <= lo_x + 0.25) | (mu >= hi_x - 0.25) | (Y.max(axis=1) <= Y.min(axis=1))
    nan = lambda v: np.where(bad, np.nan, v)
    return nan(mu), nan(s), nan(a), nan(b)


# --------------------------------------------------------------------------- analysis
def region_background(kymo, channel, region):
    """Mean photons per pixel per line in a marked region (l0, l1, p0, p1; inclusive) and its
    standard error (standard deviation of the pixel values / √number of pixel values)."""
    l0, l1, p0, p1 = (int(v) for v in region)
    vals = channel_image(kymo, channel, l0, l1 + 1)[p0:p1 + 1]
    n = vals.size
    if n == 0:
        return np.nan, np.nan
    return float(vals.mean()), float(vals.std(ddof=1) / np.sqrt(n)) if n > 1 else np.nan


def analyse(kymo, track, bg_region=None):
    """Compute the TrackResult of one track (also stored in track.result).

    bg_region: (first line, last line, first pixel, last pixel) of the kymograph's marked
    background region, used when the track's background mode is "Marked region"."""
    p = track.params
    P, L = kymo.num_pixels, kymo.num_lines
    warnings = []
    bg_sem = 0.0

    clicks = sorted(track.clicks, key=lambda c: c[0])
    li, px = to_index(kymo, [c[0] for c in clicks], [c[1] for c in clicks])
    i0 = int(np.clip(np.ceil(li.min() - 1e-9), 0, L - 1))
    i1 = int(np.clip(np.floor(li.max() + 1e-9), 0, L - 1))
    if i1 < i0:                                     # both clicks inside one line
        i0 = i1 = int(np.clip(round(float(li.mean())), 0, L - 1))
    lines = np.arange(i0, i1 + 1)
    n = len(lines)
    guide = np.clip(np.interp(lines, li, px), 0, P - 1)

    # lines summed for refinement and threshold: ± refine_lines around each line
    k = max(int(p.refine_lines), 0)
    a, b = max(i0 - k, 0), min(i1 + k, L - 1)
    C = channel_image(kymo, p.channel, a, b + 1)    # (pixels, lines a … b)
    cols = lines - a                                # the track's lines as columns of C
    block = C
    if k:
        block = uniform_filter1d(block, 2 * k + 1, axis=1, mode="nearest") * (2 * k + 1)
    S = block[:, cols]                              # (pixels, n) summed profiles

    # 1. refine the centre
    r = max(int(p.refine_px), 1)
    centre = np.full(n, np.nan)
    fit = np.full((n, 3), np.nan)                   # Gaussian a, s (px), b per line
    if p.refine.startswith("None"):
        centre[:] = guide
    else:
        c = guide.copy()
        for _ in range(2):                          # centroid: re-centre the window once
            X, Y = _windows(S, c, r)
            c_new = _centroids(Y, X)
            c = np.clip(c_new, guide - r, guide + r)   # never wander more than r from the guide
        if p.refine == "Gaussian fit":              # window centred on the centroid
            okc = np.isfinite(c)
            X, Y = _windows(S, np.where(okc, c, guide), r)
            mu, fs, fa, fb = _gauss_fit_batch(Y, X, np.where(okc, c, guide), s_max=max(r, 1))
            c = np.where(okc, mu, np.nan)
            fit = np.where(okc[:, None], np.column_stack([fa, fs, fb]), np.nan)
        centre = c
        n_fail = int(np.isnan(centre).sum())
        if n_fail:
            warnings.append(f"refinement found no photons/peak on {n_fail} of {n} lines; "
                            "the guide is used for the range there and the MSD skips them")
    pos = np.where(np.isfinite(centre), centre, guide)
    ic = np.clip(np.round(pos).astype(int), 0, P - 1)

    # mean profile aligned on the centre (raw counts per line), used for σ and the plot
    D = int(max(r, 8, np.ceil(3 * max(p.half_width_um, 0) / kymo.pixel_size_um)))
    d = np.arange(-D, D + 1)
    idx = ic[None, :] + d[:, None]
    valid = (idx >= 0) & (idx < P)
    vals = np.where(valid, C[np.clip(idx, 0, P - 1), cols[None, :]], np.nan)
    profile = np.nanmean(vals, axis=1)
    sigma_px = np.nan
    ok = np.isfinite(profile)
    if ok.sum() >= 5:
        mu, s = _gauss_fit(profile[ok], d[ok].astype(float), 0.0, s_max=D)
        if np.isfinite(mu):
            sigma_px = s

    # 2. spatial range per line
    if p.range_mode == "Fixed width":
        h = int(round(p.half_width_um / kymo.pixel_size_um))
        lo, hi = ic - h, ic + h
    elif p.range_mode == "± k·σ of profile":
        if not np.isfinite(sigma_px):
            sigma_px_use = 1.5
            warnings.append("Gaussian fit of the mean profile failed; σ = 1.5 px used")
        else:
            sigma_px_use = sigma_px
        h = int(round(p.k_sigma * sigma_px_use))
        lo, hi = ic - h, ic + h
    else:  # Threshold on the (line-summed, 1 px smoothed) profile
        sm = gaussian_filter1d(S, 1.0, axis=0, mode="nearest")
        base = np.median(sm, axis=0)
        lo = np.empty(n, int)
        hi = np.empty(n, int)
        for j in range(n):
            w0, w1 = max(ic[j] - r, 0), min(ic[j] + r, P - 1)
            pk = w0 + int(np.argmax(sm[w0:w1 + 1, j]))
            level = base[j] + p.threshold * (sm[pk, j] - base[j])
            below = np.flatnonzero(sm[:pk, j] < level)
            lo[j] = below[-1] + 1 if len(below) else 0
            below = np.flatnonzero(sm[pk + 1:, j] < level)
            hi[j] = pk + below[0] if len(below) else P - 1
        if p.edge_lines > 0 and n > 1:
            size = 2 * int(p.edge_lines) + 1
            lo = np.round(median_filter(lo.astype(float), size, mode="nearest")).astype(int)
            hi = np.round(median_filter(hi.astype(float), size, mode="nearest")).astype(int)
            hi = np.maximum(hi, lo)
    lo = np.clip(lo, 0, P - 1)
    hi = np.clip(hi, 0, P - 1)

    # 3. background and intensity
    cs = np.vstack([np.zeros((1, C.shape[1])), np.cumsum(C, axis=0)])  # cs[q, t] = Σ_{p<q} C[p, t]

    def band_sum(x0, x1, cols):
        x0 = np.clip(x0, 0, P)
        x1 = np.clip(x1, 0, P)
        return cs[x1, cols] - cs[x0, cols], x1 - x0

    raw_sum, _ = band_sum(lo, hi + 1, cols)
    if p.bg_mode == "Local bands":
        g, w = max(int(p.bg_gap_px), 0), max(int(p.bg_width_px), 1)
        s1, n1 = band_sum(lo - g - w, lo - g, cols)
        s2, n2 = band_sum(hi + 1 + g, hi + 1 + g + w, cols)
        npx_bg = (n1 + n2).astype(float)
        bg_sum = s1 + s2
        if (npx_bg == 0).any():
            warnings.append("background bands fall outside the kymograph on some lines")
        kb = max(int(p.bg_lines), 0)
        if kb and n > 1:
            size = 2 * kb + 1
            bg_sum = uniform_filter1d(bg_sum, size, mode="nearest")
            npx_bg = uniform_filter1d(npx_bg, size, mode="nearest")
        bg = np.divide(bg_sum, npx_bg, out=np.zeros(n), where=npx_bg > 0)
    elif p.bg_mode == "Marked region":
        if bg_region is None:
            bg = np.zeros(n)
            warnings.append("no background region marked on this kymograph: background = 0")
        else:
            b, bg_sem = region_background(kymo, p.channel, bg_region)
            bg = np.full(n, b if np.isfinite(b) else 0.0)
            l0, l1, p0, p1 = bg_region
            inside = (lines >= l0) & (lines <= l1) & (hi >= p0) & (lo <= p1)
            if inside.any():
                warnings.append(f"the background region overlaps this track on {int(inside.sum())} lines")
    else:
        bg = np.zeros(n)
    intensity = raw_sum - (hi - lo + 1) * bg

    # 4. MSD of the refined positions (µm), lags in lines
    x = (centre + 0.5) * kymo.pixel_size_um
    # only the lags that are fitted or shown (3 × the fitted ones)
    max_lag = max(min(n // 2, 3 * max(int(p.msd_fit_lags), 4)), 1)
    lags = np.arange(1, max_lag + 1) if n > 1 else np.array([], int)
    msd = np.full(len(lags), np.nan)
    msd_n = np.zeros(len(lags), int)
    for m, lag in enumerate(lags):
        dx = x[lag:] - x[:-lag]
        dx = dx[np.isfinite(dx)]
        msd_n[m] = len(dx)
        if len(dx):
            msd[m] = float(np.mean(dx ** 2))
    lag_s = lags * kymo.line_time_s
    Dc, off = np.nan, np.nan
    K = min(int(p.msd_fit_lags), len(lags))
    use = np.isfinite(msd[:K]) & (msd_n[:K] > 0)
    if use.sum() >= 2:
        slope, icpt = np.polyfit(lag_s[:K][use], msd[:K][use], 1)
        Dc, off = slope / 2, icpt
    elif n > 1:
        warnings.append("too few lags for the MSD fit (track too short)")

    res = TrackResult(lines=lines, t=line_time(kymo, lines), guide=guide, centre=centre, lo=lo, hi=hi,
                      raw_sum=raw_sum, bg_per_px=bg, intensity=intensity, sigma_px=float(sigma_px),
                      profile_d=d, profile=profile, profile_bg=float(np.mean(bg)) if n else 0.0,
                      lag_s=lag_s, msd=msd, msd_n=msd_n, D=float(Dc), offset=float(off), fit_lags=K,
                      fit=fit, bg_sem=bg_sem, censored_start=i0 == 0, censored_end=i1 == L - 1,
                      pixel_um=kymo.pixel_size_um, line_s=kymo.line_time_s, warnings=warnings)
    track.result = res
    return res


# --------------------------------------------------------------------------- storage
def sidecar_path(h5_path):
    p = Path(h5_path)
    return p.with_name(p.stem + ".tracks.json")


def fallback_path(h5_path):
    from notes import fallback_dir
    p = Path(h5_path)
    return fallback_dir(p) / (p.stem + ".tracks.json")


def _find(h5_path):
    for p in (sidecar_path(h5_path), fallback_path(h5_path)):
        if p.is_file():
            return p
    return None


def _read_all(h5_path):
    p = _find(h5_path)
    if not p:
        return {"format": FORMAT, "kymographs": {}}, None
    with open(p, encoding="utf-8") as f:
        return json.load(f), p


def load(h5_path, kymo_name):
    """Tracks saved for one kymograph of a file, and the path they came from."""
    data, p = _read_all(h5_path)
    return [Track.from_dict(d) for d in data.get("kymographs", {}).get(kymo_name, [])], p


def load_done(h5_path, kymo_name):
    """True if event tracking of this kymograph was marked as done."""
    data, _ = _read_all(h5_path)
    return kymo_name in data.get("done", [])


def file_done(h5_path):
    """Names of the kymographs of this file marked as done (empty list if none or no tracks file)."""
    try:
        data, _ = _read_all(h5_path)
    except (OSError, ValueError):
        return []
    return list(data.get("done", []))


def load_region(h5_path, kymo_name):
    """The marked background region of a kymograph: [first line, last line, first px, last px] or None."""
    data, _ = _read_all(h5_path)
    r = data.get("background_regions", {}).get(kymo_name)
    return [int(v) for v in r] if r else None


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def save(h5_path, kymo_name, tracks, bg_region=None, done=None):
    """Store the tracks and the background region of one kymograph (others in the file are kept).

    done: True/False marks event tracking of the kymograph as (not) done; None keeps it.
    Returns the path written, or None when nothing is left and the file was deleted."""
    data, existing = _read_all(h5_path)
    kymos = data.setdefault("kymographs", {})
    regions = data.setdefault("background_regions", {})
    if tracks:
        kymos[kymo_name] = [t.to_dict() for t in tracks]
    else:
        kymos.pop(kymo_name, None)
    if bg_region:
        regions[kymo_name] = [int(v) for v in bg_region]
    else:
        regions.pop(kymo_name, None)
    if not regions:
        data.pop("background_regions")
    done_list = [k for k in data.get("done", []) if k != kymo_name]
    if done or (done is None and kymo_name in data.get("done", [])):
        done_list.append(kymo_name)
    if done_list:
        data["done"] = sorted(done_list)
    else:
        data.pop("done", None)
    data["format"] = FORMAT
    if not kymos and not regions and not done_list:
        if existing:
            existing.unlink()
        return None
    text = json.dumps(data, indent=1)
    target = existing or sidecar_path(h5_path)
    try:
        _write(target, text)
        return target
    except OSError:
        if target == fallback_path(h5_path):
            raise
        target = fallback_path(h5_path)
        _write(target, text)
        return target


# --------------------------------------------------------------------------- export
def _f(v, fmt="{:.6g}"):
    return "" if v is None or (isinstance(v, float) and not np.isfinite(v)) else fmt.format(v)


CSV_HEAD = ["file", "kymograph", "track", "label", "line", "guide_px", "centre_px",
            "fit_amplitude", "fit_sigma_px", "fit_baseline", "lo_px", "hi_px", "profile_sigma_px",
            "channel", "refine", "refine_px", "refine_lines", "range_mode", "half_width_um", "k_sigma",
            "threshold", "edge_lines", "bg_mode", "bg_gap_px", "bg_width_px", "bg_lines", "msd_fit_lags",
            "bg_line_start", "bg_line_end", "bg_px_start", "bg_px_end", "kymo_done", "event"]


def csv_rows(file_name, kymo_name, tracks, bg_region=None, done=False):
    """The raw tracking of every line of every track: no derived numbers (intensity, MSD, D …).

    Pixel p covers [p, p + 1) pixel sizes from the top of the kymograph (centre p + 0.5);
    lo_px … hi_px is inclusive; line is the index of the kymograph line (image column).
    bg_line_start … bg_px_end: the kymograph's marked background region (inclusive), if any.
    kymo_done: 1 if event tracking of the kymograph was marked as done.
    event: the event number; the red and green part of a two-colour event share it."""
    reg = ([int(v) for v in bg_region] if bg_region else [""] * 4) + [int(bool(done))]
    rows = []
    for t in tracks:
        r = t.result
        if r is None:
            continue
        p = t.params
        prm = [p.channel, p.refine, p.refine_px, p.refine_lines, p.range_mode, p.half_width_um, p.k_sigma,
               p.threshold, p.edge_lines, p.bg_mode, p.bg_gap_px, p.bg_width_px, p.bg_lines, p.msd_fit_lags] + reg
        fit = r.fit if r.fit is not None else np.full((len(r.lines), 3), np.nan)
        for j in range(len(r.lines)):
            rows.append([file_name, kymo_name, t.id, t.label, int(r.lines[j]), _f(r.guide[j], "{:.5f}"),
                         _f(r.centre[j], "{:.5f}"),
                         _f(fit[j, 0]), _f(fit[j, 1]), _f(fit[j, 2]), int(r.lo[j]), int(r.hi[j]),
                         _f(r.sigma_px)] + prm + [t.event])
    return rows


def csv_path(json_path):
    return Path(json_path).with_suffix(".csv")          # <name>.tracks.json -> <name>.tracks.csv


def _csv_text(file_name, kymo_name, track, bg_region, done):
    """The CSV rows of one track as text; kept with its result, so only changed tracks are formatted."""
    import csv
    import io
    r = track.result
    if r is None:
        return ""
    key = (file_name, kymo_name, track.id, track.event, track.label, str(track.params), str(bg_region), bool(done))
    if r.csv_cache is None or r.csv_cache[0] != key:
        buf = io.StringIO()
        csv.writer(buf, lineterminator="\n").writerows(csv_rows(file_name, kymo_name, [track], bg_region, done))
        r.csv_cache = (key, buf.getvalue())
    return r.csv_cache[1]


def save_csv(json_path, h5_path, kymo_name, tracks, bg_region=None, done=False, others=True):
    """Write <name>.tracks.csv next to the saved .tracks.json; rows of other kymographs are kept
    (others=False: the .h5 has only this kymograph, so there are none and the old file is not read).

    json_path None (the last track of the file was removed): the CSV is removed. Returns the path."""
    import csv
    import io
    if json_path is None:
        for p in (sidecar_path(h5_path), fallback_path(h5_path)):
            if csv_path(p).is_file():
                csv_path(p).unlink()
        return None
    path = csv_path(json_path)
    rows = []
    if others and path.is_file():
        with open(path, newline="", encoding="utf-8") as f:
            old = list(csv.reader(f))
        if old:                  # keep other kymographs' rows (columns matched by name)
            idx = {c: i for i, c in enumerate(old[0])}
            rows = [[r[idx[c]] if c in idx and idx[c] < len(r) else "" for c in CSV_HEAD]
                    for r in old[1:] if len(r) > 1 and r[idx.get("kymograph", 1)] != kymo_name]
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows([CSV_HEAD] + rows)
    _write(path, buf.getvalue() + "".join(_csv_text(Path(h5_path).name, kymo_name, t, bg_region, done)
                                          for t in tracks))
    return path


# --------------------------------------------------------------------------- kymograph CSV
KYMO_FORMAT = "ctrap_viewer kymograph 1"


def kymo_csv_path(json_path, kymo_name, n_kymos=1):
    """<name>.kymo.csv next to the tracks (…kymo.<kymograph>.csv if the .h5 has several kymographs)."""
    p = Path(json_path)
    stem = p.name[:-len(".tracks.json")] if p.name.endswith(".tracks.json") else p.stem
    if n_kymos > 1:
        safe = "".join(c if c.isalnum() or c in " -_" else "_" for c in kymo_name).strip()
        return p.with_name(f"{stem}.kymo.{safe}.csv")
    return p.with_name(f"{stem}.kymo.csv")


def kymo_header(file_name, kymo, display):
    """The # lines at the top of a kymograph CSV, as (key, value) pairs."""
    h = [("format", KYMO_FORMAT), ("file", file_name), ("kymograph", kymo.name),
         ("pixels", kymo.num_pixels), ("lines", kymo.num_lines),
         ("pixel_size_um", repr(float(kymo.pixel_size_um))), ("line_time_s", repr(float(kymo.line_time_s))),
         ("t0_s", repr(float(kymo_time_origin(kymo)))), ("channels", ", ".join(kymo.images))]
    for k in ("display", "colormap", "time_binning", "position_binning", "blur_sigma_px", "background"):
        h.append((k, display[k]))
    for ch in kymo.images:
        c = display.get(ch)
        if c:
            h.append((ch, f"on={int(c['on'])}, min={c['min']!r}, max={c['max']!r}, gamma={c['gamma']!r}"))
    return [(k, str(v)) for k, v in h]


def read_kymo_header(path):
    """The (key, value) header of a kymograph CSV, or None if the file does not exist / is not one."""
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if not line.startswith("#"):
                    break
                k, _, v = line[1:].strip().partition(" = ")
                out.append((k, v))
    except OSError:
        return None
    return out if out and out[0] == ("format", KYMO_FORMAT) else None


def display_from_header(header):
    """The display settings (as ImageControls.settings() gives them) from a kymograph CSV header."""
    h = dict(header)
    d = {k: h[k] for k in ("display", "colormap", "background")}
    d.update(time_binning=int(h["time_binning"]), position_binning=int(h["position_binning"]),
             blur_sigma_px=float(h["blur_sigma_px"]))
    for ch in (c.strip() for c in h["channels"].split(",")):
        if ch in h:
            v = dict(kv.split("=", 1) for kv in h[ch].split(", "))
            d[ch] = {"on": v["on"] == "1", "min": float(v["min"]), "max": float(v["max"]),
                     "gamma": float(v["gamma"])}
    return d


def _int_rows(data):
    """The rows of an integer array ≥ 0 as CSV bytes (same as np.savetxt with "%d", but much faster and
    without keeping other threads waiting)."""
    v = data.reshape(-1)
    D = len(str(int(v.max()))) if v.size else 1
    out = np.empty((v.size, D + 1), np.uint8)
    keep = np.ones((v.size, D + 1), bool)
    for k in range(D):                        # digit k from the left; leading zeros are left out
        q = v // 10 ** (D - 1 - k)
        out[:, k] = 48 + q % 10
        if k < D - 1:
            keep[:, k] = q > 0
    out[:, D] = ord(",")
    out[data.shape[1] - 1::data.shape[1], D] = ord("\n")
    return out[keep].tobytes()


def write_kymo_csv(path, header, kymo):
    """Header lines '# key = value', then one row per line: line, <channel>_<pixel>… (photon counts).

    If the file is already there for this kymograph, its counts are copied and only the header is new."""
    path = Path(path)
    chans = list(kymo.images)
    tmp = path.with_name(path.name + ".tmp")
    path.parent.mkdir(parents=True, exist_ok=True)
    top = "".join(f"# {k} = {v}\n" for k, v in header).encode()
    data_keys = ("format", "file", "kymograph", "pixels", "lines", "channels")
    old, new = dict(read_kymo_header(path) or []), dict(header)
    with open(tmp, "wb") as f:
        f.write(top)
        if old and all(old.get(k) == new[k] for k in data_keys):
            with open(path, "rb") as g:
                pos = 0
                while g.readline().startswith(b"#"):
                    pos = g.tell()
                g.seek(pos)
                shutil.copyfileobj(g, f, 1 << 20)
        else:
            f.write((",".join(["line"] + [f"{c}_{p}" for c in chans for p in range(kymo.num_pixels)])
                     + "\n").encode())
            for a in range(0, kymo.num_lines, 200):
                b = min(a + 200, kymo.num_lines)
                f.write(_int_rows(np.column_stack([np.arange(a, b)] + [kymo.images[c][:, a:b].T for c in chans])
                                  .astype(np.int64)))
    os.replace(tmp, path)
    return path
