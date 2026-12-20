"""Polymer models for force-distance curves."""

import numpy as np
from scipy.optimize import curve_fit

KT_25C = 4.11  # pN·nm at 25 °C


def odijk_distance(F, Lc_um, Lp_nm, S_pN, kT=KT_25C):
    """Extensible worm-like chain (Odijk 1995): extension (µm) at force F (pN).

    d = Lc · (1 − ½·√(kT / (F·Lp)) + F / S)       valid for F ≳ 0.5 pN, below overstretching.
    """
    F = np.asarray(F, dtype=float)
    with np.errstate(invalid="ignore", divide="ignore"):
        return Lc_um * (1 - 0.5 * np.sqrt(kT / (F * Lp_nm)) + F / S_pN)


def fit_odijk(distance_um, force_pN, fmin, fmax, p0=(16.5, 50.0, 1500.0), kT=KT_25C):
    """Least-squares fit of d(F) to the points with fmin ≤ F ≤ fmax.

    Returns (params (Lc, Lp, S), standard errors, number of points used).
    """
    m = np.isfinite(distance_um) & np.isfinite(force_pN) & (force_pN >= fmin) & (force_pN <= fmax)
    m &= force_pN > 0
    if m.sum() < 5:
        raise ValueError(f"Only {int(m.sum())} points between {fmin:g} and {fmax:g} pN; need at least 5.")
    F, d = force_pN[m], distance_um[m]
    popt, pcov = curve_fit(lambda f, Lc, Lp, S: odijk_distance(f, Lc, Lp, S, kT), F, d, p0=p0,
                           bounds=([0.1, 1.0, 10.0], [100.0, 500.0, 1e5]), maxfev=20000)
    return popt, np.sqrt(np.diag(pcov)), int(m.sum())
