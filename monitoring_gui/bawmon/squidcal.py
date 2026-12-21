"""SQUID calibration: V_Phi per crystal (channel) and conversion of voltage spectra to flux.

Table: settings.SQUID_TABLE (comment lines start with '#'). A row applies from its valid_from
(Europe/Rome) until the next row of the same crystal; a future gain calibration only has to
append rows.

Flux amplitude spectral density threading the SQUID loop:
    ASD_Phi [uPhi0/sqrt(Hz)] = sqrt(PSD_V [V^2/Hz]) / V_Phi [V/Phi0] * 1e6
"""
from __future__ import annotations

import csv
import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from . import settings

ROME = ZoneInfo("Europe/Rome")
FLUX_UNIT = "µΦ0/√Hz"


def load_calibration(path: Path | None = None) -> list[dict]:
    path = settings.SQUID_TABLE if path is None else Path(path)
    with open(path) as fh:
        rows = list(csv.DictReader(line for line in fh if not line.lstrip().startswith("#")))
    for r in rows:
        r["valid_from_ts"] = dt.datetime.strptime(r["valid_from"], "%Y-%m-%d %H:%M").replace(tzinfo=ROME).timestamp()
        r["V_phi"] = float(r["V_phi_V_per_Phi0"])
    return rows


def calibration(crystal: str, t: float, rows: list[dict] | None = None) -> dict | None:
    """Row valid for `crystal` at unix time t (latest valid_from <= t), or None."""
    rows = load_calibration() if rows is None else rows
    ok = [r for r in rows if r["crystal"] == crystal and r["valid_from_ts"] <= t]
    return max(ok, key=lambda r: r["valid_from_ts"]) if ok else None


def vphi(crystal: str, t: float, rows: list[dict] | None = None) -> float | None:
    r = calibration(crystal, t, rows)
    return None if r is None else r["V_phi"]


def flux_asd(psd_v: np.ndarray, v_phi: float) -> np.ndarray:
    """V^2/Hz -> uPhi0/sqrt(Hz)."""
    return np.sqrt(psd_v) / v_phi * 1e6


def flux_from_v_asd(asd_v, v_phi: float):
    """V/sqrt(Hz) -> uPhi0/sqrt(Hz) (e.g. the Lorentzian background bg)."""
    return np.asarray(asd_v) / v_phi * 1e6
