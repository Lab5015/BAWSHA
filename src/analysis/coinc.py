"""All tones around optimum-filter triggers, and around any instant.

A trigger is an OF event with SNR > of.EVENT_SNR (4) of any tone, row-edge artefacts excluded
(from the per-tone results of of.of_features). Triggers closer than WIN_POST are merged into one
window. For each window and every tone of the file we keep WIN_PRE s before and WIN_POST s after the
first trigger (10 s in total, long enough for the high-Q modes to decay):
    raw z (complex64, volts, DC removed, as GwReader.get_IQ) and filtered |y| (float32, SNR units).

`around_tone` gives one tone around any instant from a short stretch of data (Event inspector):
the filter is built from the noise of that stretch and normalised on it.
"""
from __future__ import annotations

import numpy as np

from . import of

WIN_PRE = 2.0           # s before the trigger
WIN_POST = 8.0          # s after the trigger
CTX_S = 120.0           # s of data read on each side of an instant, for the noise spectrum and the SNR


def triggers(of_results: dict) -> dict:
    """Every non-edge OF event above EVENT_SNR of all tones of a file, sorted by (counter) time.

    of_results: {tone: of.of_features dict, or None}.
    """
    t, w, snr, tone = [], [], [], []
    for tn, d in of_results.items():
        if d is None:
            continue
        m = (np.asarray(d["ev_snr"]) > of.EVENT_SNR) & ~np.asarray(d["ev_edge"], bool)
        t += list(np.asarray(d["ev_t"])[m])
        w += list(np.asarray(d["ev_wall"])[m])
        snr += list(np.asarray(d["ev_snr"])[m])
        tone += [tn] * int(m.sum())
    o = np.argsort(t)
    return {"t": np.asarray(t, float)[o], "wall": np.asarray(w, float)[o], "snr": np.asarray(snr, float)[o],
            "tone": np.asarray(tone, dtype="U40")[o]}


def windows(trig: dict) -> np.ndarray:
    """Start trigger index of each window: a trigger within WIN_POST of the window start joins it."""
    starts, last = [], -np.inf
    for k, t in enumerate(trig["t"]):
        if t - last > WIN_POST:
            starts.append(k)
            last = t
    return np.asarray(starts, int)


def tone_windows(dic: dict, z: np.ndarray, f_if: float, tau: float, win_t: np.ndarray,
                 pre: float = WIN_PRE, post: float = WIN_POST) -> tuple[np.ndarray, np.ndarray]:
    """Raw z and filtered |y| (SNR, per-block normalisation as of.of_features) of one tone of one
    file in [t - pre, t + post) for every t of win_t (counter time, s). NaN outside the file.

    Returns Z (complex64) and A (float32), shape (len(win_t), samples).
    """
    fs, fir = float(dic["fs"]), float(dic["fir_dec"])
    nb, bl = np.atleast_2d(dic["i"]).shape
    r = of.filter_stream(z, fs, f_if, tau, block=of.BLOCK_ROWS * bl)
    a = np.abs(r["y"]).astype(np.float32)
    a[~r["valid"]] = np.nan
    t_smp = (np.repeat(np.asarray(dic["counter"], float) / (fs * fir), bl) + np.tile(np.arange(bl) / fs, nb))
    lo_n, hi_n = int(round(pre * fs)), int(round(post * fs))
    Z = np.full((len(win_t), lo_n + hi_n), np.nan + 1j * np.nan, np.complex64)
    A = np.full((len(win_t), lo_n + hi_n), np.nan, np.float32)
    for j, t in enumerate(win_t):
        k = int(np.searchsorted(t_smp, t))
        lo, hi = max(k - lo_n, 0), min(k + hi_n, z.size)
        Z[j, lo - (k - lo_n):hi - (k - lo_n)] = z[lo:hi]
        A[j, lo - (k - lo_n):hi - (k - lo_n)] = a[lo:hi]
    return Z, A


def around_tone(dic: dict, z: np.ndarray, t: float, f_if: float, tau: float,
                pre: float = WIN_PRE, post: float = WIN_POST) -> dict | None:
    """One tone in [t - pre, t + post] (epoch s, wall clock from t0) from a stretch of data around t
    (dic, z from get_reso_data(tone, t - CTX_S, t + CTX_S) + get_IQ).

    The filter is built from the noise of the stretch and normalised so that E|y|^2 = 1 there
    (median |y| = sqrt(ln 2)). Returns {"t" (s from t), "z" = |z|/sigma, "y" (SNR), "i", "q" = I/sigma,
    Q/sigma, "sigma_V" (Rayleigh sigma, V)}, or None if t is not in the stretch or the stretch is
    shorter than 3 filter windows.
    """
    nb, bl = np.atleast_2d(dic["i"]).shape
    fs = float(dic["fs"])
    ts = (np.repeat(np.atleast_1d(dic["t0"]).astype(float), bl) + np.tile(np.arange(bl) / fs, nb))
    if not (ts[0] <= t <= ts[-1]):
        return None
    if z.size < 3 * of.window_length(tau, fs):
        return None
    r = of.filter_stream(z, fs, f_if, tau)
    y = np.abs(r["y"])
    y[~r["valid"]] = np.nan
    y /= np.nanmedian(y) / np.sqrt(np.log(2))
    sig = np.median(np.abs(z)) / np.sqrt(2 * np.log(2))     # Rayleigh sigma = sigma of I (and of Q)
    m = (ts >= t - pre) & (ts <= t + post)
    zm = z[m] / sig
    return {"t": ts[m] - t, "z": np.abs(zm).astype(np.float32), "y": y[m].astype(np.float32),
            "i": zm.real.astype(np.float32), "q": zm.imag.astype(np.float32), "sigma_V": float(sig)}
