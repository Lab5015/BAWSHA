"""Mode parameters (frequency offset from the LO, linewidth, decay time) per tone.

Built from the temperature scans of a run (e.g. ~/data/runs/Run12/daq/First_test_<T>mK.gw,
same layout as the daily files): whole-file two-sided Welch PSD (1-block segments, 0.1 Hz)
of the continuous acquisition (group 0) and the Lorentzian fit of linefit.fit_peak. Stored
as a CSV table (FIELDS), e.g. monitoring_gui/data/mode_table_run12.csv.

Convention (BAUSCIA monitor skill): tau is the AMPLITUDE decay time,
FWHM = 2 Gamma = 1 / (pi tau), i.e. tau = 1 / (2 pi Gamma), Q = pi f tau.

Choice of the filter parameters (user, 2026-12-01: daily data at ~15 mK; lines
are easier to fit at higher T; Gamma not expected to depend on T at these
temperatures, the frequency may drift):
  - linewidth / tau: from the 200 mK scan (LINEWIDTH_T_MK);
  - frequency: the line fitted on the same day when that fit is good, otherwise
    the 20 mK scan (FREQ_T_MK), provided its fit found the same line (Gamma
    within a factor 3 of the 200 mK one), otherwise the 200 mK value.
"""
from __future__ import annotations

import csv
import re
from pathlib import Path

import numpy as np

from rw.gw_handler import open_closed

from . import linefit, psd

FREQ_T_MK = 20.0
LINEWIDTH_T_MK = 200.0
MIN_GAMMA_HZ = 0.05             # a fitted Gamma below half a 0.1 Hz bin is a line, not a resolved mode
FIELDS = ("tone", "T_mK", "LO_frequency", "f_if_Hz", "Gamma_Hz", "dGamma_Hz", "tau_s", "Q",
          "A2_V2Hz", "chi2_ndof", "valid", "n_blocks")


def scan_files(directory) -> list[tuple[float, Path]]:
    """(T_mK, path) of the *<T>mK*.gw scans in `directory`, sorted by temperature."""
    out = []
    for p in sorted(Path(directory).glob("*.gw")):
        m = re.search(r"(\d+(?:\.\d+)?)mK", p.name)
        if m:
            out.append((float(m.group(1)), p))
    return sorted(out)


def fit_tone(reader, tone: str) -> dict:
    dic = reader.get_reso_data(tone, dtype=np.float32)[0]
    _, z = reader.get_IQ(dic)
    bl = dic["i"].shape[1]
    fs = float(dic["fs"])
    f, p = psd.welch_two_sided(z, fs, bl)
    fit = linefit.fit_peak(f, p, float(dic["LO_frequency"]), span=5.0, fmin=1.0, fmax=90.0)
    G = fit["Gamma"][0]
    return {"LO_frequency": float(dic["LO_frequency"]), "f_if_Hz": fit["fc"][0], "Gamma_Hz": G,
            "dGamma_Hz": fit["Gamma"][1], "tau_s": 1 / (2 * np.pi * G), "Q": fit["Q"][0],
            "A2_V2Hz": fit["A"][0] ** 2, "chi2_ndof": fit["chi2_ndof"], "valid": bool(fit["valid"]),
            "n_blocks": int(dic["i"].shape[0])}


def build_table(scan_dir, table_path, progress=print) -> list[dict]:
    """Fit every tone of every scan in `scan_dir` and write the table to `table_path` (CSV)."""
    rows = []
    for T, p in scan_files(scan_dir):
        reader = open_closed(p)
        for tone in reader.get_tones_labels():
            if tone.startswith("nada"):
                continue
            progress(f"{p.name}: {tone}")
            try:
                rows.append({"tone": tone, "T_mK": T, **fit_tone(reader, tone)})
            except Exception as ex:
                progress(f"  fit failed: {type(ex).__name__}: {ex}")
    table_path = Path(table_path)
    table_path.parent.mkdir(parents=True, exist_ok=True)
    with open(table_path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r[k] for k in FIELDS})
    return rows


def load_table(path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    with open(path) as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        for k in FIELDS[1:]:
            r[k] = (r[k] == "True") if k == "valid" else float(r[k])
    return rows


def _usable(r) -> bool:
    return r is not None and r["valid"] and r["Gamma_Hz"] >= MIN_GAMMA_HZ


def reference_params(tone: str, table: list[dict]) -> dict | None:
    """Table parameters of `tone`: Gamma (tau) from 200 mK, f_if from 20 mK if it is the same line.

    Returns {f_if_Hz, Gamma_Hz, tau_s, f_from, gamma_from, f_spread_lw} or None. f_spread_lw is the
    spread of f_if over the usable temperatures in units of the reference linewidth (FWHM).
    """
    rows = {r["T_mK"]: r for r in table if r["tone"] == tone}
    use = {T: r for T, r in rows.items() if _usable(r)}
    if not use:
        return None
    rg = use.get(LINEWIDTH_T_MK) or use[min(use)]
    G = rg["Gamma_Hz"]
    rf = use.get(FREQ_T_MK)
    if rf is None or not (G / 3 <= rf["Gamma_Hz"] <= 3 * G):
        rf = rg
    fs = np.array([r["f_if_Hz"] for r in use.values() if G / 3 <= r["Gamma_Hz"] <= 3 * G])
    return {"f_if_Hz": rf["f_if_Hz"], "LO_frequency": rf["LO_frequency"], "Gamma_Hz": G, "tau_s": 1 / (2 * np.pi * G),
            "f_from": f"{rf['T_mK']:g} mK", "gamma_from": f"{rg['T_mK']:g} mK",
            "f_spread_lw": float(np.ptp(fs) / (2 * G)) if fs.size else 0.0}


def tau_from_day(feats: dict, default: float = 1.0) -> float:
    """Amplitude decay time tau = 1/(2 pi Gamma) from the whole-file PSD fit of psd.slice_features,
    clipped to [0.1, 10] s; `default` if the fit fails."""
    try:
        fit = psd.day_fit(feats)
        tau = 1.0 / (2 * np.pi * fit["Gamma"][0])
        return float(np.clip(tau, 0.1, 10.0)) if np.isfinite(tau) else default
    except Exception:
        return default


def of_params(feats: dict | None, tone: str, table: list[dict]) -> dict | None:
    """Optimum-filter parameters of `tone` for one file.

    f_if: the day's own fit (psd.slice_features of the file) if valid and MIN_GAMMA_HZ <= Gamma <= 5 Hz,
          else the table (reference_params, moved with the LO if the LO changed);
    Gamma (tau = 1/(2 pi Gamma)): the table, else the day's fit.
    Returns {f_if, tau, Gamma, source[, day_minus_table_fwhm]} or None.
    """
    ref = reference_params(tone, table)
    day = None
    if feats is not None:
        try:
            fit = psd.day_fit(feats)
            if fit["valid"] and MIN_GAMMA_HZ <= fit["Gamma"][0] <= 5.0:
                day = {"f_if": fit["fc"][0], "Gamma": fit["Gamma"][0]}
        except Exception:
            day = None
    lo_day = feats["LO_frequency"] if feats is not None else None
    if day is not None:
        f_if, f_src = day["f_if"], "day fit"
    elif ref is not None:
        f_if, f_src = ref["f_if_Hz"], ref["f_from"]
        if lo_day is not None:                        # same mode if the LO was moved
            f_if = ref["LO_frequency"] + ref["f_if_Hz"] - lo_day
    else:
        return None
    if ref is not None:
        G, g_src = ref["Gamma_Hz"], ref["gamma_from"]
    else:
        G, g_src = day["Gamma"], "day fit"
    out = {"f_if": float(f_if), "tau": float(1 / (2 * np.pi * G)), "Gamma": float(G),
           "source": f"f {f_src}, Γ {g_src}"}
    if day is not None and ref is not None:           # pitfall check: distance day line - table line
        out["day_minus_table_fwhm"] = float((day["f_if"] - ref["f_if_Hz"]) / (2 * G))
    return out
