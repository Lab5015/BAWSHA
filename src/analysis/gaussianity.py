"""Gaussianity (Rayleigh) checks of the raw lock-in data z = I + jQ.

Noise model: I, Q independent zero-mean Gaussians with the same sigma, so |z|
is Rayleigh distributed, P(|z| > x sigma) = exp(-x^2 / 2), sigma_I/sigma_Q = 1,
corr(I, Q) = 0, pseudo-variance |<z^2>| / <|z|^2> = 0.

Robust sigma = median(|z|) / sqrt(2 ln 2) (not pulled up by a few loud samples).
Tail ratio at k: N(|z| > k sigma) / (N exp(-k^2/2)), expected 1. Neighbouring
samples are correlated (thermal line), so counts scatter more than Poisson.
Raw hits: samples with |z| > 6.6 sigma, grouped within tau of each other; a hit
within 5 samples of a row boundary is marked as a probable acquisition artefact.
Times of hits come from the hardware counter (counter / (fs * fir_dec)), not t0.

For a look at the outliers, the N_LOUD loudest groups of samples (merged within
tau) are kept with the raw time series (|z|, I, Q in units of sigma) in a window
of +- LOUD_WINDOW_TAUS tau (at least 1 s, at most 8 s) around them.

Thresholds (fixed beforehand, from the BAUSCIA monitor skill): tail ratio at
4 sigma > 1.3, any raw hit above 6.6 sigma.

Per 10-min slice (SLICE_ROWS rows) the same counts, and the histogram of |z| / (slice sigma) in
SL_EDGES bins, are also stored with the slice's own robust sigma (sl_* arrays, wall-clock times
from t0), so that distributions and tail ratios can be summed over any interval, also across
files (gaussianity.sum_slices, dist_summary).
"""
from __future__ import annotations

import numpy as np

SQRT_2LN2 = np.sqrt(2 * np.log(2))
HIST_EDGES = np.round(np.arange(0.0, 15.0 + 1e-9, 0.01), 2)   # |z|/sigma bins
N_TOP = 10000                  # largest samples kept exactly (tail of the survival curve)
TAIL_K = (3.0, 4.0, 5.0)
RAW_HIT_SIGMA = 6.6
TAIL_FLAG = 1.3                # flag: tail ratio at 4 sigma above this
ROW_EDGE_SAMPLES = 5
N_LOUD = 8                     # loudest groups kept with their time series
LOUD_WINDOW_TAUS = 3.0
SLICE_ROWS = 60                # 10-min slices for the time-resolved tail counts
SL_EDGES = np.round(np.arange(0.0, 10.0 + 1e-9, 0.02), 2)   # per-slice histogram bins (|z|/sigma or |y|)


def rayleigh_sigma(absz: np.ndarray) -> float:
    return float(np.median(absz)) / SQRT_2LN2


def loudest_groups(x: np.ndarray, gap: int, n_groups: int, n_cand: int = 5000) -> list[int]:
    """Indices of the n loudest samples of x that are more than `gap` samples apart (greedy)."""
    k = min(n_cand, x.size)
    cand = np.argpartition(x, x.size - k)[x.size - k:]
    cand = cand[np.argsort(x[cand])[::-1]]
    chosen: list[int] = []
    for i in cand:
        if all(abs(int(i) - c) > gap for c in chosen):
            chosen.append(int(i))
            if len(chosen) == n_groups:
                break
    return chosen


def rayleigh_features(z2d: np.ndarray, counter: np.ndarray, fs: float, fir_dec: float,
                      tau: float = 1.0, t0: np.ndarray | None = None) -> dict:
    """Statistics of one tone and file. z2d: (rows, row_len) complex, volts."""
    nrow, bl = z2d.shape
    z = z2d.ravel()
    a = np.abs(z)
    sigma = rayleigh_sigma(a)
    x = (a / sigma).astype(np.float32)
    n = x.size

    hist, _ = np.histogram(x, HIST_EDGES)
    overflow = int(np.count_nonzero(x >= HIST_EDGES[-1]))
    k = min(N_TOP, n)
    top = np.sort(np.partition(x, n - k)[n - k:])[::-1]          # descending

    I = z.real.astype(np.float64)
    Q = z.imag.astype(np.float64)
    sI, sQ = I.std(), Q.std()
    corr = float(np.mean((I - I.mean()) * (Q - Q.mean())) / (sI * sQ))
    # pseudo-variance |<z^2>| / <|z|^2>, with <z^2> = <I^2 - Q^2> + 2j <I Q>
    pv = float(np.abs(np.mean(I * I - Q * Q) + 2j * np.mean(I * Q)) / np.mean(I * I + Q * Q))

    counts = np.array([np.count_nonzero(x > kk) for kk in TAIL_K])
    ratios = counts / (n * np.exp(-np.array(TAIL_K) ** 2 / 2))

    # time-resolved: per 10-min slice, counts above k * (slice sigma)
    a2 = a.reshape(nrow, bl)
    wall0 = (np.atleast_1d(t0).astype(np.float64) if t0 is not None
             else counter.astype(np.float64) / (fs * fir_dec))
    sl_t0, sl_t1, sl_n, sl_sigma, sl_counts, sl_hist, sl_over = [], [], [], [], [], [], []
    for r0 in range(0, nrow, SLICE_ROWS):
        blk = a2[r0:r0 + SLICE_ROWS].ravel()
        s_b = rayleigh_sigma(blk)
        xb = blk / s_b
        sl_hist.append(np.histogram(xb, SL_EDGES)[0])
        sl_over.append(int(np.count_nonzero(xb >= SL_EDGES[-1])))
        sl_t0.append(wall0[r0])
        sl_t1.append(wall0[min(r0 + SLICE_ROWS, nrow) - 1] + bl / fs)
        sl_n.append(blk.size)
        sl_sigma.append(s_b)
        sl_counts.append([np.count_nonzero(blk > kk * s_b) for kk in TAIL_K])
    slices = {"sl_t0": np.array(sl_t0), "sl_t1": np.array(sl_t1), "sl_n": np.array(sl_n, dtype=np.int64),
              "sl_sigma": np.array(sl_sigma), "sl_counts": np.array(sl_counts, dtype=np.int64).reshape(-1, len(TAIL_K)),
              "sl_hist": np.array(sl_hist, dtype=np.uint32), "sl_over": np.array(sl_over, dtype=np.int64)}

    # raw hits, grouped within tau (common clock of the file = hardware counter)
    idx = np.flatnonzero(x > RAW_HIT_SIGMA)
    t_row = counter.astype(np.float64) / (fs * fir_dec)
    hit_t, hit_x, hit_edge = [], [], []
    if idx.size:
        t = t_row[idx // bl] + (idx % bl) / fs
        start = 0
        for j in range(1, idx.size + 1):
            if j == idx.size or t[j] - t[j - 1] > tau:
                seg = np.arange(start, j)
                m = seg[np.argmax(x[idx[seg]])]
                col = idx[m] % bl
                hit_t.append(t[m])
                hit_x.append(float(x[idx[m]]))
                hit_edge.append(bool(col < ROW_EDGE_SAMPLES or col >= bl - ROW_EDGE_SAMPLES))
                start = j
    # loudest groups with their raw time series
    W = int(round(np.clip(LOUD_WINDOW_TAUS * tau, 1.0, 8.0) * fs))
    L_idx, L_t, L_w, L_x, L_col, L_edge, s_a, s_i, s_q = [], [], [], [], [], [], [], [], []
    for k0 in loudest_groups(x, max(int(tau * fs), 1), N_LOUD):
        lo, hi = k0 - W, k0 + W + 1
        pl, ph = max(0, -lo), max(0, hi - n)
        seg = z[max(lo, 0):min(hi, n)] / sigma
        col = k0 % bl
        L_idx.append(k0)
        L_t.append(t_row[k0 // bl] + col / fs)
        L_w.append(np.nan if t0 is None else float(t0[k0 // bl]) + col / fs)
        L_x.append(float(x[k0]))
        L_col.append(col)
        L_edge.append(bool(col < ROW_EDGE_SAMPLES or col >= bl - ROW_EDGE_SAMPLES))
        s_a.append(np.pad(np.abs(seg), (pl, ph), constant_values=np.nan).astype(np.float32))
        s_i.append(np.pad(seg.real, (pl, ph), constant_values=np.nan).astype(np.float32))
        s_q.append(np.pad(seg.imag, (pl, ph), constant_values=np.nan).astype(np.float32))
    nl = len(L_idx)
    loud = {"loud_idx": np.array(L_idx, dtype=np.int64), "loud_t": np.array(L_t), "loud_wall": np.array(L_w),
            "loud_x": np.array(L_x), "loud_col": np.array(L_col, dtype=np.int64),
            "loud_edge": np.array(L_edge, dtype=bool),
            "loud_abs": np.array(s_a).reshape(nl, 2 * W + 1), "loud_i": np.array(s_i).reshape(nl, 2 * W + 1),
            "loud_q": np.array(s_q).reshape(nl, 2 * W + 1), "loud_dt": (np.arange(2 * W + 1) - W) / fs,
            "row_len": bl, "fs": float(fs)}
    return {**loud, **slices, "sigma": sigma, "n": n, "hist": hist.astype(np.int64), "overflow": overflow,
            "top": top, "sigma_I_over_Q": float(sI / sQ), "corr_IQ": corr, "pseudo_var": pv,
            "tail_k": np.array(TAIL_K), "tail_counts": counts, "tail_ratio": ratios,
            "hit_t": np.array(hit_t), "hit_x": np.array(hit_x), "hit_edge": np.array(hit_edge, dtype=bool),
            "tau": float(tau), "t_start": float(t_row[0])}


def survival_curve(feat: dict):
    """(x, P(|z|/sigma > x)): histogram edges for the bulk, exact points for the largest N_TOP samples."""
    n = feat["n"]
    hist = feat["hist"]
    above = (np.cumsum(hist[::-1])[::-1] + feat["overflow"])     # N(x >= left edge of each bin)
    xe, se = HIST_EDGES[:-1], above / n
    top = np.asarray(feat["top"], dtype=float)
    if top.size:
        keep = xe < top[-1]
        xt = top[::-1]
        st = (np.arange(top.size)[::-1] + 1) / n                  # P(X >= top_i)
        return np.r_[xe[keep], xt], np.r_[se[keep], st]
    return xe, se


def flags(feat: dict) -> list[str]:
    out = []
    r4 = feat["tail_ratio"][list(feat["tail_k"]).index(4.0)]
    if r4 > TAIL_FLAG:
        out.append(f"tail(4σ) = {r4:.2f} > {TAIL_FLAG}")
    nh = int(np.count_nonzero(~feat["hit_edge"]))
    ne = int(np.count_nonzero(feat["hit_edge"]))
    if nh:
        out.append(f"{nh} raw hit(s) > {RAW_HIT_SIGMA}σ")
    if ne:
        out.append(f"{ne} row-edge hit(s)")
    return out


# ---------------------------------------------------------------- distributions summed over slices
PERIOD_TAIL_K = (3.0, 5.0)


def sum_slices(d: dict | None, t0: float, t1: float):
    """Sum the per-slice histograms (sl_* arrays of rayleigh_features or of.of_features) of the
    slices whose centre lies in [t0, t1). Returns (hist, over, n, seconds) or None."""
    if d is None or "sl_hist" not in d:
        return None
    mid = 0.5 * (d["sl_t0"] + d["sl_t1"])
    m = (mid >= t0) & (mid < t1)
    if not m.any():
        return None
    return (d["sl_hist"][m].astype(np.int64).sum(0), int(d["sl_over"][m].sum()), int(d["sl_n"][m].sum()),
            float(np.sum(d["sl_t1"][m] - d["sl_t0"][m])))


def fit_rayleigh(hist: np.ndarray, over: int, n: int, smin: float = 1e-3, smax: float = 0.95) -> float:
    """Scale s of S(x) = exp(-x^2/(2 s^2)) from the survival of a histogram (SL_EDGES bins):
    least squares of log S = -x^2/(2 s^2) through the origin, on the bulk smin < S < smax.
    (Noise alone: s = 1 for raw |z|/sigma, s = 1/sqrt(2) for the filtered |y|, since E|y|^2 = 1.)"""
    if n <= 0:
        return np.nan
    above = np.cumsum(hist[::-1])[::-1] + over            # N(x >= left edge)
    x, S = SL_EDGES[:-1], above / n
    m = (S > smin) & (S < smax)
    if m.sum() < 5:
        return np.nan
    u, v = x[m] ** 2, -np.log(S[m])
    slope = np.sum(u * v) / np.sum(u * u)                 # v = u / (2 s^2)
    return float(np.sqrt(1 / (2 * slope)))


def count_above(hist: np.ndarray, over: int, x: float) -> float:
    """N(X > x) from the histogram (SL_EDGES bins), linear inside the bin."""
    if x >= SL_EDGES[-1]:
        return float(over)
    i = int(np.searchsorted(SL_EDGES, x, side="right") - 1)
    frac = (SL_EDGES[i + 1] - x) / (SL_EDGES[i + 1] - SL_EDGES[i])
    return float(hist[i] * frac + hist[i + 1:].sum() + over)


def poisson_p(c, e) -> float:
    """Probability of a count at least as far from the expectation e as c (one-sided, in the observed
    direction) for Poisson statistics. Samples above 3-5 sigma are ~independent (clusters of 1.0-1.1
    samples, 1.26 for the longest tau), so the plain Poisson is adequate."""
    from scipy.stats import poisson
    if not (np.isfinite(c) and e > 0):
        return np.nan
    c = int(round(c))
    return float(poisson.sf(c - 1, e) if c >= e else poisson.cdf(c, e))


def dist_summary(hist, over, n, tail_k=PERIOD_TAIL_K) -> dict:
    """Rayleigh scale s of a summed histogram and, for each k, the count above k s, its expectation
    n exp(-k^2/2), their ratio and the Poisson p (keys c<k>, e<k>, r<k>, p<k>)."""
    s = fit_rayleigh(hist, over, n)
    out = {"hist": hist, "over": over, "n": n, "s": s}
    for k in tail_k:
        c = count_above(hist, over, k * s) if np.isfinite(s) else np.nan
        e = n * np.exp(-k * k / 2)
        out[f"c{k:g}"], out[f"e{k:g}"] = c, e
        out[f"r{k:g}"] = c / e if e > 0 else np.nan
        out[f"p{k:g}"] = poisson_p(c, e)
    return out


def is_flag(r, p, ratio_bound: float, p_max: float) -> bool:
    """Tail flag: ratio outside [1/x, x] AND statistically significant (Poisson p below p_max)."""
    return bool(np.isfinite(r) and (r > ratio_bound or r < 1 / ratio_bound) and np.isfinite(p) and p < p_max)
