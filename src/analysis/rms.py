"""Per-block RMS of each tone and detection of abrupt changes (steps, spikes).

z comes from GwReader.get_IQ (volts, global DC removed); RMS is computed on each
acquisition block (block_len samples, ~9.77 s).
"""
from __future__ import annotations

import numpy as np
from scipy import ndimage


def block_rms(reader, tone: str) -> dict:
    """RMS of z = I + jQ for every block of a tone.

    rms_k = sqrt(mean(|z|^2)) over block k, with z from reader.get_IQ(dic)
    (DC removed with the mean over the whole file). Also returns the per-block
    std (fluctuation around the block mean) to tell noise changes from DC shifts.
    """
    dic = reader.get_reso_data(tone)[0]
    t, z = reader.get_IQ(dic)
    nb, bl = np.atleast_2d(dic["i"]).shape
    zb = z.reshape(nb, bl)
    rms = np.sqrt(np.mean(np.abs(zb) ** 2, axis=1))
    std = np.sqrt(np.mean(np.abs(zb - zb.mean(axis=1, keepdims=True)) ** 2, axis=1))
    return {"t0": np.atleast_1d(dic["t0"]).astype(float), "rms": rms, "std": std,
            "fs": float(dic["fs"]), "block_len": bl, "LO_frequency": float(dic["LO_frequency"])}


def _mad(x: np.ndarray) -> float:
    return 1.4826 * float(np.median(np.abs(x - np.median(x))))


def detect_steps(rms: np.ndarray, window: int = 31, rel_thresh: float = 0.2,
                 nsigma: float = 6.0) -> dict:
    """Abrupt level changes in a per-block RMS series.

    step_k = log(median(rms[k:k+W]) / median(rms[k-W:k])), the change in level
    between the W blocks after and before block k. A step is flagged where
    |step| > log(1 + rel_thresh) and |step| > nsigma * robust scatter of step;
    consecutive flagged blocks are merged into one event at the largest |step|.
    Returns the step series and a list of events (index, relative change).
    """
    lr = np.log(np.asarray(rms, dtype=float))
    n = len(lr)
    step = np.full(n, np.nan)
    if n >= 2 * window:
        # m[j] = median(lr[j:j+W]); step[k] = m[k] - m[k-W] for k in [W, n-W]
        m = np.median(np.lib.stride_tricks.sliding_window_view(lr, window), axis=1)
        k = np.arange(window, n - window + 1)
        step[k] = m[k] - m[k - window]
    valid = np.isfinite(step)
    scatter = _mad(step[valid]) if valid.sum() > 10 else np.nan
    thr = max(np.log1p(rel_thresh), nsigma * scatter if np.isfinite(scatter) else 0)
    hit = valid & (np.abs(np.nan_to_num(step)) > thr)
    events = []
    k = 0
    while k < n:
        if hit[k]:
            j = k
            while j + 1 < n and hit[j + 1]:
                j += 1
            seg = np.arange(k, j + 1)
            kmax = seg[np.argmax(np.abs(step[seg]))]
            events.append({"idx": int(kmax), "rel_change": float(np.expm1(step[kmax]))})
            k = j + 1
        else:
            k += 1
    return {"step": step, "threshold_log": thr, "scatter_log": scatter, "events": events}


def detect_spikes(rms: np.ndarray, window: int = 31, nsigma: float = 8.0) -> dict:
    """Single-block outliers: |log rms - running median| > nsigma * MAD."""
    lr = np.log(rms)
    base = ndimage.median_filter(lr, size=window, mode="nearest")
    dev = lr - base
    s = _mad(dev)
    idx = np.where(np.abs(dev) > nsigma * s)[0]
    return {"dev": dev, "scatter_log": s, "idx": idx}


def rms_files(paths, tone: str, progress=None) -> dict | None:
    """block_rms of one tone over several files, concatenated in time order."""
    from rw.gw_handler import open_closed
    parts = []
    for p in paths:
        if progress:
            progress(f"RMS {tone}: {p.name}")
        reader = open_closed(p)
        if tone not in reader.get_tones_labels():
            continue
        parts.append(block_rms(reader, tone))
    if not parts:
        return None
    t0 = np.concatenate([x["t0"] for x in parts])
    o = np.argsort(t0, kind="stable")
    return {"t0": t0[o],
            "rms": np.concatenate([x["rms"] for x in parts])[o],
            "std": np.concatenate([x["std"] for x in parts])[o],
            "LO_frequency": parts[0]["LO_frequency"]}
