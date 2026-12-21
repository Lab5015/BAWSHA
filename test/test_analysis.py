#!/usr/bin/env python
"""Validation of src/analysis on simulated data (from the BAW monitor notebooks 06 and 08).

Noise: circular complex Gaussian, white floor + Lorentzian thermal line at f_if = 20 Hz, tau = 1 s,
fs = 262.144 Hz, rows of 2560 samples. Run from the repository root:

    PYTHONPATH=src python test/test_analysis.py
"""
import numpy as np
from scipy import signal

from analysis import gaussianity, of, psd
from process import filters

FS, FIR_DEC, BL = 262.144, 468750.0, 2560
TAU, F_IF = 1.0, 20.0


def simulated_noise(hours, line_amp, seed):
    nrow = int(hours * 3600 * FS / BL)
    n = nrow * BL
    rng = np.random.default_rng(seed)
    # Lorentzian line: complex one-pole resonator driven by circular white noise, + white floor
    pole = np.exp(-1 / (TAU * FS) + 2j * np.pi * F_IF / FS)
    w = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) / np.sqrt(2)
    line = signal.lfilter([1.0], [1.0, -pole], w)
    floor = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) / np.sqrt(2)
    z = (line_amp * line / line.std() + floor).astype(np.complex64)
    counter = (np.arange(nrow) * BL * FIR_DEC).astype(np.int64)   # contiguous rows
    return z, counter, nrow, rng


def test_filter_event_default_unchanged():
    """filters.OF.filter_event(domain="time") without the new arguments = the code before them."""
    rng = np.random.default_rng(0)
    for n in (64, 65):
        H = np.fft.fft(rng.normal(size=n) + 1j * rng.normal(size=n))
        x = rng.normal(size=1000) + 1j * rng.normal(size=1000)
        h = np.roll(np.fft.ifft(H), n // 2)
        old = signal.oaconvolve(x, h, mode="full")[n // 2: n // 2 + len(x)]
        assert np.array_equal(filters.OF(H=H).filter_event(x), old)


def test_nps_matches_welch():
    """psd.nps = Welch (Hann, no overlap, two-sided) * fs * n, the J of process.filters.PSD."""
    z, _, _, _ = simulated_noise(0.2, 0.3, 3)
    n = of.window_length(TAU, FS)
    _, p = signal.welch(z, FS, window="hann", nperseg=n, noverlap=0, return_onesided=False, scaling="density")
    assert np.allclose(psd.nps(z, FS, n), p * FS * n, rtol=1e-5)


def test_rayleigh_sim():
    """Notebook 06: noise passes the Gaussianity checks; two spikes are found, one at a row edge."""
    z, counter, nrow, _ = simulated_noise(3, 0.05, 1)
    n = z.size
    noise = gaussianity.rayleigh_features(z.reshape(nrow, BL), counter, FS, FIR_DEC, tau=TAU)
    zi = z.copy()
    s = gaussianity.rayleigh_sigma(np.abs(z))
    zi[n // 3] += 10 * s                      # spike in the middle of a row
    zi[(nrow // 2) * BL + 1] += 9 * s         # spike 1 sample after a row boundary
    inj = gaussianity.rayleigh_features(zi.reshape(nrow, BL), counter, FS, FIR_DEC, tau=TAU)
    assert abs(noise["sigma_I_over_Q"] - 1) < 0.01 and abs(noise["corr_IQ"]) < 0.01 and noise["pseudo_var"] < 0.01
    assert np.all(np.abs(noise["tail_ratio"][:2] - 1) < 0.15) and len(noise["hit_x"]) == 0
    assert len(inj["hit_x"]) == 2 and inj["hit_edge"].tolist() == [False, True]
    assert abs(inj["hit_t"][0] - (n // 3) / FS) < 1 / FS


def test_of_sim():
    """Notebook 08: E|y|^2 = 1 and Rayleigh tails on noise; ring-downs recovered at their SNR and onset."""
    z0, counter, nrow, rng = simulated_noise(6, 0.3, 2)
    N = z0.size
    noise = of.of_features(z0.reshape(nrow, BL), counter, FS, FIR_DEC, F_IF, TAU)
    assert abs(noise["mean_power"] - 1) < 0.1 and np.all(np.abs(noise["tail_ratio"][:2] - 1) < 0.2)

    n = of.window_length(TAU, FS)
    S = of.template_spectrum(n, FS, F_IF, TAU)
    r1 = of.peak_response(of.optimum_filter(S, psd.nps(z0, FS, n)), S)     # SNR of a unit amplitude
    levels, n_rep = [5, 8, 12, 20], 12
    snrs = [s for s in levels for _ in range(n_rep)]
    spacing = int(N * 0.85 / len(snrs))
    onsets = [int(N * 0.05) + k * spacing + int(rng.integers(0, 2560)) for k in range(len(snrs))]
    z = z0.copy()
    tt = np.arange(int(12 * TAU * FS)) / FS
    for snr, k0 in zip(snrs, onsets):
        z[k0:k0 + tt.size] += (snr / r1) * np.exp(-tt / TAU) * np.exp(2j * np.pi * F_IF * tt) * np.exp(1j * 0.7)
    inj = of.of_features(z.reshape(nrow, BL), counter, FS, FIR_DEC, F_IF, TAU)
    rec = []
    for snr, k0 in zip(snrs, onsets):
        j = np.argmin(np.abs(inj["ev_idx"] - k0))
        dt = (inj["ev_idx"][j] - k0) / FS
        found = abs(dt) < 0.5
        rec.append((snr, inj["ev_snr"][j] if found else np.nan, dt if found else np.nan))
    rec = np.array(rec)
    for s in levels:
        r = rec[rec[:, 0] == s]
        assert np.isfinite(r[:, 1]).mean() >= (0.75 if s == 5 else 1.0)       # SNR 5 can fall below 4
        assert np.nanmax(np.abs(r[:, 2])) < 0.05
        if s >= 8:                                # at SNR 5 the threshold selects upward fluctuations
            assert abs(np.nanmean(r[:, 1]) / s - 1) < 0.1


def test_get_iq_single_block():
    """GwReader.get_IQ on a file with one acquisition (i, q 1D, t0 scalar)."""
    from rw.gw_handler import GwReader
    dic = {"i": np.arange(8.0), "q": np.zeros(8), "t0": 100.0, "fs": 4.0}
    t, z = GwReader.get_IQ(None, dic)
    assert t.shape == (8,) and t[0] == 100.0 and np.isclose(t[-1], 101.75) and np.isclose(z.real.mean(), 0)


if __name__ == "__main__":
    import time
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        t0 = time.time()
        fn()
        print(f"{name}: passed ({time.time() - t0:.1f} s)")
