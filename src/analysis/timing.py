"""Timestamp / block-continuity checks for .gw files, built on rw.gw_handler.GwReader.

Per block the file stores t0 (unix time of the first sample, s) and counter
(ADC clock ticks). Expected relations for a block of `block_len` samples:
    counter step = block_len * fir_dec          (ticks)
    t0 step      = block_len / fs               (s)
    f_clk        = fs * fir_dec                 (Hz, 122.88 MHz for fw 4)
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from rw.gw_handler import open_closed


def tone_timing(reader, tone: str) -> dict:
    """t0, counter, fs, fir_dec, block lengths of all blocks of a tone (GwReader.get_timing)."""
    return reader.get_timing(tone)


def check_blocks(t0: np.ndarray, counter: np.ndarray, fs: float, fir_dec: float,
                 block_len: int) -> dict:
    """Continuity checks of one tone's block timestamps and counters.

    - counter steps vs block_len*fir_dec: missing blocks, partial (non-integer) steps,
      backward/duplicate counters,
    - t0 steps vs block_len/fs: gaps, backward/duplicate t0,
    - t0 vs counter linear fit: effective clock (ppm vs nominal) and timestamp
      residuals (jitter), robust to gaps.
    """
    n = len(t0)
    T = block_len / fs
    dc_exp = block_len * fir_dec
    f_clk_nom = fs * fir_dec
    out = {"n_blocks": n, "T_block": T, "dc_expected": dc_exp}
    if n < 2:
        return out

    dc = np.diff(counter).astype(float)
    ratio = dc / dc_exp
    k = np.rint(ratio)
    # Old firmware (block_len 2558) latches the counter in units of 256 samples:
    # steps of 10 or 9 units around the true 2558 samples. Tolerate one quantum.
    quantum = 256 * fir_dec
    out["counter_ok_steps"] = int(np.sum(ratio == 1))
    out["counter_missing_blocks"] = int(np.sum(np.where(k > 1, k - 1, 0)))
    out["counter_gap_idx"] = np.where(k > 1)[0]
    out["counter_nonexact_steps"] = int(np.sum(np.abs(ratio - k) > 1e-9))
    out["counter_partial_steps"] = int(np.sum(np.abs(dc - k * dc_exp) > quantum))
    out["counter_dup"] = int(np.sum(dc == 0))
    out["counter_backward"] = int(np.sum(dc < 0))
    out["counter_backward_or_dup"] = int(np.sum(dc <= 0))

    dt = np.diff(t0)
    m = np.rint(dt / T)
    out["t0_dt_median"] = float(np.median(dt))
    out["t0_dt_min"] = float(dt.min())
    out["t0_dt_max"] = float(dt.max())
    out["t0_missing_blocks"] = int(np.sum(np.where(m > 1, m - 1, 0)))
    out["t0_gap_idx"] = np.where(m > 1)[0]
    out["t0_dup"] = int(np.sum(dt == 0))
    out["t0_backward_or_dup"] = int(np.sum(dt <= 0))
    out["t0_off_grid"] = int(np.sum(np.abs(dt - m * T) > 0.05 * T))   # step not a multiple of T

    # timestamps vs counter: t0 = a + (counter - c0)/f_clk
    x = (counter - counter[0]).astype(float)
    good = np.isfinite(t0)
    slope, icpt = np.polyfit(x[good], t0[good], 1)
    resid = t0 - (icpt + slope * x)
    out["f_clk_fit"] = 1.0 / slope
    out["clock_ppm"] = (1.0 / slope / f_clk_nom - 1) * 1e6
    out["resid"] = resid
    out["resid_rms_ms"] = float(np.std(resid) * 1e3)
    out["resid_maxabs_ms"] = float(np.max(np.abs(resid)) * 1e3)
    out["expected_blocks_from_counter"] = int(round((counter[-1] - counter[0]) / dc_exp)) + 1
    return out


def file_timing(path, tones: list[str] | None = None) -> dict:
    """Run tone_timing + check_blocks on every tone of a file; compare tones with each other.

    Returns {"tones": {tone: checks}, "ref": reference tone, "t0_ref": ...,
             "tones_t0_differ": [...], "tones_counter_differ": [...]}.
    """
    reader = open_closed(path)
    tones = reader.get_tones_labels() if tones is None else tones
    res, raw = {}, {}
    for tone in tones:
        tt = tone_timing(reader, tone)
        raw[tone] = tt
        res[tone] = {**check_blocks(tt["t0"], tt["counter"], tt["fs"], tt["fir_dec"], tt["block_len"]),
                     "fs": tt["fs"], "fir_dec": tt["fir_dec"], "block_len": tt["block_len"],
                     "block_len_all": tt["block_len_all"], "n_locs": tt["n_locs"]}
    ref = tones[0]
    t0_diff, c_diff = [], []
    for tone in tones[1:]:
        a, b = raw[ref], raw[tone]
        if a["t0"].shape != b["t0"].shape or np.max(np.abs(a["t0"] - b["t0"])) > 1e-6:
            t0_diff.append(tone)
        if a["counter"].shape != b["counter"].shape or np.any(a["counter"] != b["counter"]):
            c_diff.append(tone)
    return {"tones": res, "ref": ref, "t0_ref": raw[ref]["t0"], "counter_ref": raw[ref]["counter"],
            "tones_t0_differ": t0_diff, "tones_counter_differ": c_diff}


def file_summary(path) -> tuple[dict, dict]:
    """One-row summary of file_timing (worst tone for each check) plus the raw result."""
    r = file_timing(path)
    ch = r["tones"]
    ref = ch[r["ref"]]
    row = {
        "file": Path(path).name,
        "start": float(r["t0_ref"].min()),
        "stop": float(r["t0_ref"].max() + ref["T_block"]),
        "n_tones": len(ch),
        "n_blocks": ref["n_blocks"],
        "block_len": ref["block_len"],
        "missing_counter": max(c.get("counter_missing_blocks", 0) for c in ch.values()),
        "missing_t0": max(c.get("t0_missing_blocks", 0) for c in ch.values()),
        "partial": max(c.get("counter_partial_steps", 0) for c in ch.values()),
        "duplicates": max(max(c.get("counter_dup", 0), c.get("t0_dup", 0)) for c in ch.values()),
        "backward": max(c.get("counter_backward", 0) for c in ch.values()),
        "tones_differ": len(set(r["tones_t0_differ"]) | set(r["tones_counter_differ"])),
    }
    row["hours"] = (row["stop"] - row["start"]) / 3600
    row["ok"] = not any(row[k] for k in ("missing_counter", "missing_t0", "partial",
                                         "duplicates", "backward", "tones_differ"))
    return row, r
