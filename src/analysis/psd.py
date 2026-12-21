"""Spectra of the complex lock-in stream z = I + jQ (volts, from GwReader.get_IQ).

Two quantities, one convention (two-sided, Hann window, constant detrend):
  - density p(f) in V^2/Hz: `welch_two_sided` (frequencies sorted from -fs/2 to +fs/2,
    positive = above the LO), for display, fits and spectrograms;
  - J(f) = p(f) * fs * n in numpy-FFT units (fftfreq order), the noise spectrum of the
    optimum filter: `nps`, computed with process.filters.PSD on consecutive n-sample
    segments (no overlap).

PSDs over arbitrary data spans (whole days, several days combined, chunks of a day): for each
(file, tone) the data are read once with get_reso_data + get_IQ (DC removed over the file),
then the blocks whose t0 falls in each requested time window are transformed with Welch.
PSDs from several files are combined as a Welch average weighted by the number of segments
of each file; files are never spliced together.
"""
from __future__ import annotations

import numpy as np
from scipy import signal

from process import filters
from rw.gw_handler import open_closed

from . import linefit


def welch_two_sided(z: np.ndarray, fs: float, nperseg: int, **kw) -> tuple[np.ndarray, np.ndarray]:
    """Welch PSD (input units^2/Hz) of a complex series, frequencies sorted (-fs/2 ... +fs/2).

    Default 50 % overlap; extra keywords go to scipy.signal.welch (e.g. noverlap=0).
    """
    f, p = signal.welch(z, fs, nperseg=nperseg, scaling="density", return_onesided=False, **kw)
    o = np.argsort(f)
    return f[o], p[o]


def nps(z: np.ndarray, fs: float, n: int) -> np.ndarray:
    """Noise spectrum J of a stream for the optimum filter (numpy-FFT units, fftfreq order).

    Mean over the consecutive n-sample segments of z (the incomplete tail is dropped) of the
    two-sided Hann periodogram: J = PSD * fs * n, as process.filters.PSD.
    """
    k = len(z) // n
    return filters.PSD(np.asarray(z)[:k * n].reshape(k, n), 1.0 / fs, window="hann")[1]


def n_welch_segments(n_samples: int, nperseg: int) -> int:
    """Number of Welch segments with the default 50% overlap."""
    if n_samples < nperseg:
        return 0
    return (n_samples - nperseg) // (nperseg // 2) + 1


def file_time_range(path) -> tuple[float, float]:
    """(first t0, last t0 + one block duration) of a file, from its first tone."""
    reader = open_closed(path)
    tone = reader.get_tones_labels()[0]
    _, _, t0, _, _ = reader.get_times(Tname=tone, return_tstamps=True)
    t0 = np.sort(np.asarray(t0, dtype=float))
    T = float(np.median(np.diff(t0))) if len(t0) > 1 else 0.0
    return float(t0[0]), float(t0[-1]) + T


def chunk_edges(t_start: float, t_stop: float, hours: float) -> list[tuple[float, float]]:
    """Split [t_start, t_stop) into consecutive chunks of `hours` (last one may be shorter)."""
    step = hours * 3600.0
    return [(float(a), float(min(a + step, t_stop))) for a in np.arange(t_start, t_stop, step)]


def psd_windows(paths, tone: str, windows: list[tuple[float, float]], nblocks: int = 1,
                progress=None) -> list[dict | None]:
    """Welch PSD (V^2/Hz, two-sided, sorted) of one tone for each time window.

    windows: list of (tstart, tstop) in unix s; a block belongs to a window if
    tstart <= t0 < tstop. Use (-inf, inf) for everything.
    nblocks: Welch segment length in acquisition blocks (1 block = 2560 samples ~ 9.77 s).
    Returns one dict per window (None if no data): f, psd, n_seg, n_blocks,
    nperseg, fs, LO_frequency, t_first, t_last, files.
    """
    acc = [None] * len(windows)
    for p in paths:
        if progress:
            progress(f"{tone}: reading {p.name}")
        reader = open_closed(p)
        if tone not in reader.get_tones_labels():
            continue
        out = reader.get_reso_data(tone)
        if not out:
            continue
        dic = out[0]
        if np.ndim(dic["i"]) == 1:                      # single block stored as 1D
            dic["i"], dic["q"] = dic["i"][None, :], dic["q"][None, :]
        t0 = np.atleast_1d(dic["t0"]).astype(float)
        _, z = reader.get_IQ(dic)
        nb, bl = dic["i"].shape
        zb = z.reshape(nb, bl)
        n = bl * int(nblocks)
        fs = float(dic["fs"])
        lo = float(dic["LO_frequency"])
        for k, (a, b) in enumerate(windows):
            sel = (t0 >= a) & (t0 < b)
            if not sel.any():
                continue
            zz = zb[sel].ravel()
            nseg = n_welch_segments(len(zz), n)
            if nseg == 0:
                continue
            f, pxx = welch_two_sided(zz, fs, n)
            r = acc[k]
            if r is None:
                acc[k] = {"f": f, "psd_sum": pxx * nseg, "n_seg": nseg, "n_blocks": int(sel.sum()),
                          "nperseg": n, "fs": fs, "LO_frequency": lo,
                          "t_first": float(t0[sel].min()), "t_last": float(t0[sel].max()),
                          "files": [p.name], "skipped": []}
            elif r["nperseg"] != n or r["fs"] != fs or r["LO_frequency"] != lo:
                r["skipped"].append(p.name)             # incompatible settings: do not mix
            else:
                r["psd_sum"] = r["psd_sum"] + pxx * nseg
                r["n_seg"] += nseg
                r["n_blocks"] += int(sel.sum())
                r["t_first"] = min(r["t_first"], float(t0[sel].min()))
                r["t_last"] = max(r["t_last"], float(t0[sel].max()))
                r["files"].append(p.name)
        del dic, z, zb
    for r in acc:
        if r is not None:
            r["psd"] = r.pop("psd_sum") / r["n_seg"]
    return acc


def spectrogram_files(paths, tone: str, slice_blocks: int = 60, fmin: float = 0.0,
                      fmax: float = 100.0, progress=None) -> dict | None:
    """Spectrogram (V^2/Hz) of one tone over several files.

    Each slice = `slice_blocks` consecutive blocks, transformed with Welch using
    1-block segments (0.1 Hz bins), so the time resolution is slice_blocks * 9.77 s.
    Slices never straddle files. Returns t (slice centre, unix s), f, S (nf x nt).
    """
    ts, cols, f_keep = [], [], None
    for p in paths:
        if progress:
            progress(f"spectrogram {tone}: {p.name}")
        reader = open_closed(p)
        if tone not in reader.get_tones_labels():
            continue
        out = reader.get_reso_data(tone)
        if not out:
            continue
        dic = out[0]
        if np.ndim(dic["i"]) == 1:
            continue
        t0 = np.atleast_1d(dic["t0"]).astype(float)
        _, z = reader.get_IQ(dic)
        nb, bl = dic["i"].shape
        zb = z.reshape(nb, bl)
        fs = float(dic["fs"])
        T = bl / fs
        for k in range(0, nb - slice_blocks + 1, slice_blocks):
            f, pxx = welch_two_sided(zb[k:k + slice_blocks].ravel(), fs, bl)
            sel = (f >= fmin) & (f <= fmax)
            if f_keep is None:
                f_keep = f[sel]
            elif len(f[sel]) != len(f_keep):
                continue                            # different block length / fs: skip
            ts.append(t0[k] + 0.5 * slice_blocks * T)
            cols.append(pxx[sel])
        del dic, z, zb
    if not cols:
        return None
    o = np.argsort(ts)                              # files may come in any order
    return {"t": np.array(ts)[o], "f": f_keep, "S": np.array(cols)[o].T, "slice_blocks": slice_blocks}


def slice_centres(f: np.ndarray, S: np.ndarray, f_lo: float, f_peak: float, span: float = 4.0,
                  max_err: float = 0.25, max_shift: float = 1.0) -> tuple[np.ndarray, np.ndarray]:
    """Lorentzian centre fc ± error of every spectrogram slice (S: n_f x n_slices, V^2/Hz).

    Each slice is fitted with linefit.fit_peak within ±span Hz of its strongest bin, searched
    within ±1 Hz of f_peak (the line of the day). NaN where the fit fails or is invalid, the
    error exceeds max_err Hz or the centre is more than max_shift Hz from f_peak (weak lines:
    the fit follows noise).
    """
    n = S.shape[1]
    fc, dfc = np.full(n, np.nan), np.full(n, np.nan)
    for k in range(n):
        try:
            r = linefit.fit_peak(f, S[:, k], f_lo, span=span, fmin=f_peak - 1.0, fmax=f_peak + 1.0, n_fine=2)
        except Exception:
            continue
        if r["valid"] and np.isfinite(r["fc"][1]) and r["fc"][1] <= max_err and abs(r["fc"][0] - f_peak) <= max_shift:
            fc[k], dfc[k] = r["fc"]
    return fc, dfc


# ---------------------------------------------------------------- 10-min slices of one (file, tone)
SLICE_BLOCKS = 60               # 60 blocks ~ 9.8 min


def slice_features(dic: dict, z: np.ndarray, slice_blocks: int = SLICE_BLOCKS) -> dict:
    """Slice PSDs and per-block RMS of one tone of one file (dic, z from get_reso_data + get_IQ).

      S        Welch PSD (V^2/Hz, two-sided, 1-block segments = 0.1 Hz bins) of every slice of
               `slice_blocks` consecutive blocks, float32 (n_slices x n_f)
      n_seg    Welch segments per slice (weights to combine slices)
      slice_t0 / slice_t1 / slice_nb   start t0, last t0 + block, blocks per slice
      t0, rms, std   per-block RMS of z (V) and fluctuation around the block mean
    From these: whole-span PSD = weighted mean of slices (combine_slices), chunks = subsets of
    slices, multi-day = slices of several files, spectrogram = S itself (spectrogram_slices).
    """
    nb, bl = np.atleast_2d(dic["i"]).shape
    fs = float(dic["fs"])
    T = bl / fs
    t0 = np.atleast_1d(dic["t0"]).astype(float)
    zb = z.reshape(nb, bl)
    rms = np.sqrt(np.mean(np.abs(zb) ** 2, axis=1))
    std = np.sqrt(np.mean(np.abs(zb - zb.mean(axis=1, keepdims=True)) ** 2, axis=1))
    S, nseg, s0, s1, snb = [], [], [], [], []
    f = None
    for k in range(0, nb, slice_blocks):
        blk = zb[k:k + slice_blocks]
        f, pp = welch_two_sided(blk.ravel(), fs, bl)
        S.append(pp.astype(np.float32))
        nseg.append(2 * len(blk) - 1)
        s0.append(t0[k])
        s1.append(t0[min(k + slice_blocks, nb) - 1] + T)
        snb.append(len(blk))
    return {"f": f, "S": np.array(S), "n_seg": np.array(nseg), "slice_t0": np.array(s0),
            "slice_t1": np.array(s1), "slice_nb": np.array(snb), "t0": t0,
            "rms": rms.astype(np.float32), "std": std.astype(np.float32),
            "fs": fs, "block_len": bl, "LO_frequency": float(dic["LO_frequency"])}


def combine_slices(feats: list[dict], windows) -> list[dict | None]:
    """Combine slice_features of one tone (one dict per file, with "file") into one PSD per time
    window; a slice belongs to a window if its start is inside.

    Same output keys as psd_windows (f, psd, n_seg, n_blocks, nperseg, fs, LO_frequency,
    t_first, t_last, files). Files with a different LO or frequency grid than the first are skipped.
    """
    out = []
    for a, b in windows:
        acc, w, nb, files, tf, tl, ref = None, 0, 0, [], np.inf, -np.inf, None
        for d in feats:
            if d is None:
                continue
            sel = (d["slice_t0"] >= a) & (d["slice_t0"] < b)
            if not sel.any():
                continue
            if ref is not None and (d["LO_frequency"] != ref["LO_frequency"] or len(d["f"]) != len(ref["f"])):
                continue
            ref = ref or d
            s = (d["S"][sel].astype(np.float64) * d["n_seg"][sel][:, None]).sum(axis=0)
            acc = s if acc is None else acc + s
            w += int(d["n_seg"][sel].sum())
            nb += int(d["slice_nb"][sel].sum())
            tf, tl = min(tf, float(d["slice_t0"][sel].min())), max(tl, float(d["slice_t1"][sel].max()))
            files.append(d["file"])
        out.append(None if acc is None else
                   {"f": ref["f"], "psd": acc / w, "n_seg": w, "n_blocks": nb, "nperseg": ref["block_len"],
                    "fs": ref["fs"], "LO_frequency": ref["LO_frequency"], "t_first": tf, "t_last": tl,
                    "files": files, "skipped": []})
    return out


def spectrogram_slices(feats: list[dict], group: int = 1, fmin: float = -np.inf,
                       fmax: float = np.inf) -> dict | None:
    """Spectrogram from slice_features of several files; `group` consecutive slices are averaged
    (weighted by n_seg). Returns t (slice centre, unix s), f, S (n_f x n_t), slice_blocks."""
    ts, cols, f = [], [], None
    for d in sorted([d for d in feats if d is not None], key=lambda d: d["slice_t0"][0]):
        sel = (d["f"] >= fmin) & (d["f"] <= fmax)
        if f is None:
            f = d["f"][sel]
        elif sel.sum() != len(f):
            continue
        S, w = d["S"][:, sel].astype(np.float64), d["n_seg"].astype(float)
        for k in range(0, len(S), group):
            ww = w[k:k + group]
            cols.append((S[k:k + group] * ww[:, None]).sum(axis=0) / ww.sum())
            ts.append(0.5 * (d["slice_t0"][k] + d["slice_t1"][min(k + group, len(S)) - 1]))
    if not cols:
        return None
    return {"t": np.array(ts), "f": f, "S": np.array(cols).T, "slice_blocks": SLICE_BLOCKS * group}


def rms_slices(feats: list[dict]) -> dict | None:
    """Per-block RMS of slice_features of several files, in time order."""
    feats = [d for d in feats if d is not None]
    if not feats:
        return None
    t0 = np.concatenate([d["t0"] for d in feats])
    o = np.argsort(t0, kind="stable")
    return {"t0": t0[o], "rms": np.concatenate([d["rms"] for d in feats]).astype(float)[o],
            "std": np.concatenate([d["std"] for d in feats]).astype(float)[o],
            "LO_frequency": feats[0]["LO_frequency"]}


def day_fit(feats: dict, span: float = 5.0, fmin: float = 1.0, fmax: float = 90.0) -> dict:
    """Lorentzian fit (linefit.fit_peak) of the whole-file PSD of one slice_features dict."""
    p = combine_slices([feats], [(-np.inf, np.inf)])[0]
    return linefit.fit_peak(p["f"], p["psd"], p["LO_frequency"], span=span, fmin=fmin, fmax=fmax)


def slice_centres_of(feats: dict) -> dict:
    """Lorentz centre ± error of every slice, around the line of the day (strongest peak of the
    day-averaged spectrum in 1-90 Hz above the LO)."""
    S = np.asarray(feats["S"], float)
    f_peak = linefit.peak_over_floor(feats["f"], S.mean(axis=0), 1.0, 90.0)["f"]
    fc, dfc = slice_centres(feats["f"], S.T, feats["LO_frequency"], f_peak)
    return {"t": 0.5 * (feats["slice_t0"] + feats["slice_t1"]), "fc": fc, "dfc": dfc, "f_peak": f_peak}
