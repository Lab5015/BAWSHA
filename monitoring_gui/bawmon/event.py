"""Every tone around one instant (Event inspector): raw I, Q, |z| (units of the raw-noise sigma) and the
optimum-filtered |y| (SNR units, normalised on the stretch read).

Only the rows within +-coinc.CTX_S (120 s) of the instant are read (GwReader time selection), from
the closed files whose data cover it; never today's file. The filter parameters are those of the
tone in that file (cached OF entry, else the default rules of cache.of_params), or those of an OF
config file (period.OFConfig).

    data = event.around(t, pre=2, post=8, config=None, progress=print)
    # {tone: {"t" (s from t), "z", "y", "i", "q", "sigma_V", "file", "f_if", "tau", "f0"}}

Ported from the BAW monitor GUI (repo sloppate, gui/src/gwcoinc.py: around, commit 391a55c); the
filter and normalisation are analysis.coinc.around_tone.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from analysis import coinc

from . import cache, period

WIN_PRE, WIN_POST, CTX_S = coinc.WIN_PRE, coinc.WIN_POST, coinc.CTX_S


def _f0(path, tone) -> float:
    """Resonance (LO) frequency of the tone in that file, Hz (NaN if not cached)."""
    d = cache.load_tone(path, tone)
    return float(d["LO_frequency"]) if d is not None and "LO_frequency" in d else np.nan


def _params(path, tone, config) -> dict | None:
    if config is not None and tone in config.tones:
        return config.params(tone, cache.load_tone(path, tone))
    d = cache.load_of(path, tone)
    if d is not None:
        return {"f_if": float(d["f_if"]), "tau": float(d["tau"])}
    return cache.of_params(cache.load_tone(path, tone), tone)


def around(t: float, pre: float = WIN_PRE, post: float = WIN_POST, config=None, progress=print) -> dict:
    out = {}
    for path in period.files_in_period(t - CTX_S, t + CTX_S):        # closed files only
        reader = cache.open_reader(path)
        for tone in cache.monitored_tones(path):
            if tone in out:
                continue
            progress(f"{tone}: {Path(path).name}")
            dics = reader.get_reso_data(tone, float(t - CTX_S), float(t + CTX_S), dtype=np.float32) or []
            if not dics:
                continue
            dic = dics[0]
            _, z = reader.get_IQ(dic)
            par = _params(path, tone, config)
            if par is None:
                continue
            r = coinc.around_tone(dic, z, t, par["f_if"], par["tau"], pre, post)
            if r is None:
                continue
            out[tone] = {**r, "file": Path(path).name, "f_if": float(par["f_if"]), "tau": float(par["tau"]),
                         "f0": _f0(path, tone)}
    return out
