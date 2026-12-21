"""Optimum filter for ring-downs, SNR normalisation, filtered-output statistics and events.

Follows the BAUSCIA monitor skill, sections 3-4:
  - window n = 4 pi tau fs samples (even): one ring-down fits in one window;
  - noise spectrum of the same day: Welch, Hann, no overlap, two-sided;
  - template s(t) = exp(-t/tau) exp(i 2 pi f_if t), tau = amplitude decay time;
  - H(f) = K S*(f) / J(f), J = PSD fs n (numpy-FFT units), DC bin excluded,
    K such that filtered noise has E|y|^2 = 1;
  - the output of a ring-down peaks at its onset; first and last n output
    samples set to 0 and left out of every statistic;
  - normalisation to SNR per 10-min block: scale = sqrt(median|y|^2 / ln 2),
    so that for noise P(|y| > x) = exp(-x^2);
  - tail ratios N(|y| > x) / (N exp(-x^2)) at x = 2, 3, 4;
  - events: peaks of |y| above SNR 4, samples closer than tau merged;
  - per normalisation block (10 min): histogram of |y| (sl_* arrays, wall-clock times), so that the
    filtered distribution can be summed over any interval (gaussianity.sum_slices);
    expected noise events from Rice: nu(x) = 2 sqrt(pi) B x exp(-x^2) per second,
    B = rms bandwidth of the filtered noise.
Times come from the hardware counter (counter / (fs fir_dec)), the common clock
of the file. Events within 5 samples of a row boundary are marked (artefacts).
Rows are assumed contiguous (the timing checks show no gaps in the daily files).

The filter is a process.filters.OF (normalization "SNR") with the noise spectrum J of
analysis.psd.nps; filter_stream is the whole chain (template, J, H, filtering, edges, SNR
normalisation) and is the only place where it is assembled.
"""
from __future__ import annotations

import numpy as np

from process import filters

from . import gaussianity, psd

LN2 = np.log(2.0)
BLOCK_ROWS = 60                 # normalisation block: 60 rows ~ 9.8 min
EVENT_SNR = 4.0
LOUD_SNR = 10.0
SNIPPET_S = 2.0                 # +- seconds stored around each event
MAX_EVENTS = 300                # strongest events stored per tone and file (all are counted)
ROW_EDGE_SAMPLES = 5
TAIL_X = (2.0, 3.0, 4.0)
TAIL_FLAG = 1.3                 # flag: filtered tail ratio at 3 above this
SCALE_FLAG = 0.30               # flag: a block scale more than 30 % from the day median


def window_length(tau: float, fs: float) -> int:
    n = int(np.ceil(4 * np.pi * tau * fs))
    return n + (n % 2)


def ringdown_template(n: int, fs: float, f_if: float, tau: float) -> np.ndarray:
    t = np.arange(n) / fs
    return np.exp(-t / tau) * np.exp(2j * np.pi * f_if * t)


def template_spectrum(n: int, fs: float, f_if: float, tau: float) -> np.ndarray:
    """S = FFT of the n-sample template (numpy fftfreq order)."""
    return np.fft.fft(ringdown_template(n, fs, f_if, tau))


def noise_spectrum(z: np.ndarray, fs: float, n: int) -> np.ndarray:
    """Two-sided PSD (V^2/Hz) in numpy fftfreq order: Welch, Hann, n-sample segments, no overlap."""
    return psd.nps(z, fs, n) / (fs * n)


def make_filter(S: np.ndarray, J: np.ndarray) -> filters.OF:
    """process.filters.OF with template spectrum S and noise J: H = K S*/J, H(DC) = 0, E|y|^2 = 1."""
    of = filters.OF(medium=np.fft.ifft(S), NPS=J)
    of.create_filter(normalization="SNR")
    return of


def optimum_filter(S: np.ndarray, J: np.ndarray) -> np.ndarray:
    """H = K S*/J with H(DC) = 0 and E|y|^2 = 1 for noise of spectrum J."""
    return make_filter(S, J)._H


def peak_response(H: np.ndarray, S: np.ndarray) -> float:
    """Filter output at the onset for a unit-amplitude template (amplitude -> SNR)."""
    return float(np.abs(np.sum(H * S)) / len(S))


def output_bandwidth(H: np.ndarray, J: np.ndarray, fs: float) -> float:
    f = np.fft.fftfreq(len(H), 1 / fs)
    w = np.abs(H) ** 2 * J
    w = w / w.sum()
    fbar = np.sum(f * w)
    return float(np.sqrt(np.sum((f - fbar) ** 2 * w)))


def rice_rate(x: float, B: float) -> float:
    return 2 * np.sqrt(np.pi) * B * x * np.exp(-x * x)


def apply_filter(z: np.ndarray, H: np.ndarray) -> np.ndarray:
    """Linear filtering with the impulse response of H, aligned so a ring-down peaks at its onset.

    Lags m in [-(n - n/8), n/8) (the matched filter of a ring-down is anticausal), complex64;
    the first and last n output samples are set to 0.
    """
    n = len(H)
    of = filters.OF(NPS=None, H=H)
    y = of.filter_event(z, domain="time", n_causal=n // 8, dtype=np.complex64)
    y[:n] = 0
    y[-n:] = 0
    return y


def filter_stream(z: np.ndarray, fs: float, f_if: float, tau: float, block: int | None = None) -> dict:
    """Optimum filter of a continuous stream z (complex, V) with the noise spectrum of z itself.

    Returns n (window), S, J, H, y (complex64; first/last n samples 0) and valid (mask of the
    samples left after the edges). With `block` (samples), y is normalised to SNR per block
    (normalise_to_snr) and the block scales and starts are returned too.
    """
    n = window_length(tau, fs)
    S = template_spectrum(n, fs, f_if, tau)
    J = psd.nps(z, fs, n)
    H = optimum_filter(S, J)
    y = apply_filter(z, H)
    valid = np.ones(z.size, bool)
    valid[:n] = valid[-n:] = False
    out = {"n": n, "S": S, "J": J, "H": H, "y": y, "valid": valid}
    if block is not None:
        out["y"], out["scales"], out["starts"] = normalise_to_snr(y, block, valid)
    return out


def normalise_to_snr(y: np.ndarray, block: int, valid: np.ndarray):
    """Divide each block by sqrt(median|y|^2 / ln 2) (valid samples only). Returns y, scales, block starts."""
    scales, starts = [], []
    for a in range(0, len(y), block):
        sl = slice(a, min(a + block, len(y)))
        v = valid[sl]
        if v.sum() < 100:
            scales.append(np.nan)
            starts.append(a)
            continue
        p = np.abs(y[sl][v]) ** 2
        s = np.sqrt(np.median(p) / LN2)
        y[sl] /= s
        scales.append(s)
        starts.append(a)
    return y, np.array(scales), np.array(starts)


def find_events(a: np.ndarray, thr: float, gap: int) -> list[tuple[int, float]]:
    """Peaks of a (|y|) above thr; samples closer than `gap` belong to the same event."""
    idx = np.flatnonzero(a > thr)
    if idx.size == 0:
        return []
    br = np.flatnonzero(np.diff(idx) > gap)
    out = []
    for s, e in zip(np.r_[0, br + 1], np.r_[br + 1, idx.size]):
        seg = idx[s:e]
        k = seg[np.argmax(a[seg])]
        out.append((int(k), float(a[k])))
    return out


def of_features(z2d: np.ndarray, counter: np.ndarray, fs: float, fir_dec: float,
                f_if: float, tau: float, source: str = "", t0: np.ndarray | None = None) -> dict:
    """Filter one tone and file; statistics, block scales and events (with snippets)."""
    nrow, bl = z2d.shape
    z = z2d.ravel()
    N = z.size
    r = filter_stream(z, fs, f_if, tau, block=BLOCK_ROWS * bl)
    n, H, J, y, valid, scales, starts = r["n"], r["H"], r["J"], r["y"], r["valid"], r["scales"], r["starts"]
    a = np.abs(y)
    a[~valid] = 0
    av = a[valid]
    nv = av.size
    tail = np.array([np.count_nonzero(av > x) / (nv * np.exp(-x * x)) for x in TAIL_X])
    mean_p = float(np.mean(av.astype(np.float64) ** 2))
    B = output_bandwidth(H, J, fs)
    live = nv / fs
    expected4 = rice_rate(EVENT_SNR, B) * live

    t_row = counter.astype(np.float64) / (fs * fir_dec)
    ev = find_events(a, EVENT_SNR, max(int(tau * fs), 1))
    n_all = len(ev)
    ev = sorted(ev, key=lambda e: -e[1])[:MAX_EVENTS]
    L = int(round(SNIPPET_S * fs))
    sig = np.median(np.abs(z)) / np.sqrt(2 * LN2)
    e_idx, e_t, e_w, e_snr, e_ph, e_edge, sn_y, sn_z = [], [], [], [], [], [], [], []
    for k, snr in ev:
        lo, hi = k - L, k + L + 1
        pad_lo, pad_hi = max(0, -lo), max(0, hi - N)
        yy = np.pad(a[max(lo, 0):min(hi, N)], (pad_lo, pad_hi), constant_values=np.nan)
        zz = np.abs(z[max(lo, 0):min(hi, N)])
        s_loc = np.median(zz) / np.sqrt(2 * LN2) if zz.size else sig
        zz = np.pad(zz / s_loc, (pad_lo, pad_hi), constant_values=np.nan)
        col = k % bl
        e_idx.append(k)
        e_t.append(t_row[k // bl] + col / fs)
        e_w.append(np.nan if t0 is None else float(t0[k // bl]) + col / fs)     # wall clock, display only
        e_snr.append(snr)
        e_ph.append(float(np.angle(y[k])))
        e_edge.append(bool(col < ROW_EDGE_SAMPLES or col >= bl - ROW_EDGE_SAMPLES))
        sn_y.append(yy.astype(np.float32))
        sn_z.append(zz.astype(np.float32))
    # per normalisation block (= 10-min slice of the Rayleigh cache): histogram of |y| (valid samples)
    edges = gaussianity.SL_EDGES
    wall0 = np.atleast_1d(t0).astype(np.float64) if t0 is not None else t_row
    blk = BLOCK_ROWS * bl
    sl_t0, sl_t1, sl_n, sl_hist, sl_over = [], [], [], [], []
    for a0 in range(0, N, blk):
        sl = slice(a0, min(a0 + blk, N))
        v = a[sl][valid[sl]]
        r0, r1 = a0 // bl, (min(a0 + blk, N) - 1) // bl
        sl_t0.append(wall0[r0])
        sl_t1.append(wall0[r1] + bl / fs)
        sl_n.append(v.size)
        sl_hist.append(np.histogram(v, edges)[0])
        sl_over.append(int(np.count_nonzero(v >= edges[-1])))
    good = scales[np.isfinite(scales)]
    dev = np.abs(good / np.median(good) - 1) if good.size else np.array([0.0])
    return {"sl_t0": np.array(sl_t0), "sl_t1": np.array(sl_t1), "sl_n": np.array(sl_n, dtype=np.int64),
            "sl_hist": np.array(sl_hist, dtype=np.uint32), "sl_over": np.array(sl_over, dtype=np.int64),
            "f_if": float(f_if), "tau": float(tau), "n_window": n, "source": source,
            "B_Hz": B, "livetime_s": live, "mean_power": mean_p, "tail_x": np.array(TAIL_X),
            "tail_ratio": tail, "expected_events4": expected4, "n_events4": n_all,
            "n_loud": int(sum(s > LOUD_SNR for _, s in ev)),
            "block_scale": scales, "block_t": t_row[np.minimum(starts // bl, nrow - 1)],
            "scale_max_dev": float(dev.max()),
            "ev_idx": np.array(e_idx, dtype=np.int64), "ev_t": np.array(e_t), "ev_wall": np.array(e_w), "ev_snr": np.array(e_snr),
            "ev_phase": np.array(e_ph), "ev_edge": np.array(e_edge, dtype=bool),
            "snip_y": np.array(sn_y).reshape(len(ev), 2 * L + 1), "snip_z": np.array(sn_z).reshape(len(ev), 2 * L + 1),
            "snip_dt": (np.arange(2 * L + 1) - L) / fs}


def flags(d: dict) -> list[str]:
    out = []
    r3 = d["tail_ratio"][list(d["tail_x"]).index(3.0)]
    if r3 > TAIL_FLAG:
        out.append(f"tail(3) = {r3:.2f} > {TAIL_FLAG}")
    if d["n_loud"]:
        out.append(f"{d['n_loud']} loud event(s) > SNR {LOUD_SNR:g}")
    if d["scale_max_dev"] > SCALE_FLAG:
        out.append(f"block scale {100 * d['scale_max_dev']:.0f}% from median")
    if np.any(d["ev_edge"]):
        out.append(f"{int(np.count_nonzero(d['ev_edge']))} row-edge event(s)")
    return out


# ---------------------------------------------------------------- event figures
def filtered_snr(z: np.ndarray, block_len: int, fs: float, f_if: float, tau: float):
    """|y| in SNR units, exactly as of_features (whole-file noise spectrum, block normalisation).
    Also returns volts_per_snr per sample: initial ring-down amplitude [V] = SNR * volts_per_snr."""
    block = BLOCK_ROWS * block_len
    r = filter_stream(z, fs, f_if, tau, block=block)
    a = np.abs(r["y"])
    a[~r["valid"]] = 0
    v_per_snr = np.repeat(r["scales"], block)[:z.size] / peak_response(r["H"], r["S"])
    return a, v_per_snr


def narrowband_ratio(z: np.ndarray, t: np.ndarray, fs: float, f_if: float, t_ref: float,
                     avg_s: float = 0.25, ref_s: float = 180.0) -> np.ndarray:
    """Narrow-band amplitude around f_if over the background (method of Run12/daq/temp.txt):
    z * exp(-2 pi i f_if t), complex moving average over avg_s (band ~ 1/avg_s = 4 Hz), modulus,
    divided by its median over the ref_s seconds before t_ref. NaN outside the computed range."""
    out = np.full(z.size, np.nan)
    sl = np.flatnonzero((t >= t_ref - ref_s - 2 * avg_s) & (t <= t_ref + 60))
    if sl.size == 0:
        return out
    zz, tt = z[sl], t[sl]
    zd = zz * np.exp(-2j * np.pi * f_if * (tt - t_ref))
    L = max(int(round(avg_s * fs)), 1)
    amp = np.abs(np.convolve(zd, np.ones(L) / L, mode="same"))
    ref = (tt >= t_ref - ref_s) & (tt < t_ref)
    out[sl] = amp / np.median(amp[ref])
    return out
