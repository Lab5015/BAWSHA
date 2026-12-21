"""Lorentzian fit of a resonance line in a two-sided PSD (V^2/Hz) around the LO.

Model (amplitude spectral density): ASD = sqrt(A^2 / (1 + ((f - fc)/Gamma)^2) + bg^2),
Gamma = HWHM (Hz), fc = offset from the LO (Hz). Amplitude decay time tau = 1 / (2 pi Gamma),
Q = (f_LO + fc) / (2 Gamma).
"""
from __future__ import annotations

import numpy as np
from scipy import ndimage


def lorentz_asd(f, A, fc, Gamma, bg):
    """ASD model: Lorentzian in power plus flat background in quadrature.

    PSD = A^2 / (1 + ((f - fc)/Gamma)^2) + bg^2 ; returns sqrt(PSD).
    Gamma is the HWHM (Hz). Same model as Run12/daq/GWReader.ipynb.
    """
    return np.sqrt(A**2 / (1 + ((f - fc) / Gamma)**2) + bg**2)


def fit_lorentz(f_data: np.ndarray, y_data: np.ndarray):
    """Least-squares fit of lorentz_asd to y_data = sqrt(PSD) with iminuit.

    Uncertainty per point = std of the tails (|f - f_max| > 30% of the span).
    Returns (Minuit, sigma).
    """
    from iminuit import Minuit
    from iminuit.cost import LeastSquares

    i_max = np.argmax(y_data)
    df = np.mean(np.diff(f_data))

    tail = np.abs(f_data - f_data[i_max]) > 0.3 * (f_data.max() - f_data.min())
    sigma = np.std(y_data[tail]) if tail.sum() > 2 else np.std(y_data)
    if sigma <= 0:
        sigma = 1e-3 * y_data.max()

    bg0 = np.median(y_data)
    A0 = np.sqrt(max(y_data[i_max]**2 - bg0**2, 0.0))
    if A0 == 0:
        A0 = y_data[i_max]
    fc0 = f_data[i_max]
    above = np.where(y_data**2 - bg0**2 > A0**2 / 2)[0]
    Gamma0 = max((f_data[above[-1]] - f_data[above[0]]) / 2, df) if len(above) > 1 else df

    cost = LeastSquares(f_data, y_data, sigma, lorentz_asd)
    m = Minuit(cost, A=A0, fc=fc0, Gamma=Gamma0, bg=bg0)
    m.limits["A"] = (0, None)
    m.limits["bg"] = (0, None)
    m.limits["Gamma"] = (df / 10, f_data.max() - f_data.min())
    m.limits["fc"] = (f_data.min(), f_data.max())
    m.migrad()
    m.hesse()
    return m, sigma


def peak_over_floor(f: np.ndarray, p: np.ndarray, fmin: float, fmax: float) -> dict:
    """Highest PSD bin in [fmin, fmax] relative to the median PSD of that band.

    Cheap alternative to `strongest_peak` for very fine frequency grids.
    """
    sel = (f >= fmin) & (f <= fmax)
    fs_, ps_ = f[sel], p[sel]
    floor = float(np.median(ps_))
    k = int(np.argmax(ps_))
    return {"f": float(fs_[k]), "psd": float(ps_[k]), "floor": floor, "ratio": float(ps_[k] / floor)}


def strongest_peak(f: np.ndarray, p: np.ndarray, fmin: float, fmax: float,
                   bg_width_hz: float = 2.0) -> dict:
    """Largest PSD excess over a running-median background in [fmin, fmax].

    Returns frequency, PSD at peak, background there, and their ratio.
    """
    df = f[1] - f[0]
    width = max(3, int(round(bg_width_hz / df)) | 1)
    bg = ndimage.median_filter(p, size=width, mode="nearest")
    sel = (f >= fmin) & (f <= fmax)
    ratio = np.where(sel, p / bg, 0.0)
    k = int(np.argmax(ratio))
    return {"f": float(f[k]), "psd": float(p[k]), "bg": float(bg[k]), "ratio": float(ratio[k])}


def fit_peak(f: np.ndarray, psd: np.ndarray, f_lo: float, span: float = 5.0,
             fmin: float = 1.0, fmax: float = 90.0, n_fine: int = 2000) -> dict:
    """Find the strongest bin in [fmin, fmax], fit lorentz_asd within ±span Hz.

    Q = (f_LO + fc) / (2 Gamma), i.e. mode frequency over FWHM.
    Returns fit values/errors, chi2/ndof, validity, the data window (PSD) and a
    smooth fit curve (PSD) on n_fine points for plotting.
    """
    f_max = peak_over_floor(f, psd, fmin, fmax)["f"]
    sel = np.abs(f - f_max) <= span
    f_data, y_data = f[sel], np.sqrt(psd[sel])
    m, sigma = fit_lorentz(f_data, y_data)
    v, e = m.values, m.errors
    ndof = len(f_data) - m.nfit
    f0 = f_lo + v["fc"]
    Q = f0 / (2 * v["Gamma"])
    f_fine = np.linspace(f_data.min(), f_data.max(), n_fine)
    return {
        **{k: (v[k], e[k]) for k in ("A", "fc", "Gamma", "bg")},
        "Q": (Q, Q * e["Gamma"] / v["Gamma"]),
        "f0": f0,
        "chi2_ndof": m.fval / ndof,
        "valid": m.fmin.is_valid,
        "sigma_asd": sigma,
        "f_data": f_data,
        "psd_data": y_data**2,
        "f_fine": f_fine,
        "psd_fit": lorentz_asd(f_fine, *v) ** 2,
    }
