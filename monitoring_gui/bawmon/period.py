"""Analysis over a time interval, independent of the day files ("continuous" data).

The interval [t0, t1] (unix s) is covered by the closed daily files whose data overlap it.
Per tone, from the cache of every such file (10-min slices whose centre lies in the interval):
  - raw distribution: histogram of |z| / (slice sigma) (Rayleigh entry);
  - filtered distribution: histogram of the optimum-filter output |y| in SNR units (OF entry);
  - optimum-filter events whose wall time lies in the interval (row-edge artefacts excluded;
    only events above of.EVENT_SNR = 4 are cached, the threshold is applied by the caller).
Both distributions are fitted with a Rayleigh survival (gaussianity.dist_summary).

Optimum-filter parameters: the default rules (cache.of_params), or a config file with the
structure of the mode table (OFConfig): then f_if and Gamma come from the file for the tones it
lists, and the filter is rerun on the raw data (cached under of_custom/<hash>/).

Entries missing from the cache are computed from the raw file (slow) and cached, under the same
locks as the daemon: if the daemon is computing an entry, the caller waits for it.

    rows, info = period.summary(t0, t1)
"""
from __future__ import annotations

import csv
import hashlib
import json
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from analysis import gaussianity, modes
from rw import gw_handler

from . import cache, settings

DAY_S = 86400.0
EDGES = gaussianity.SL_EDGES
TAIL_K = gaussianity.PERIOD_TAIL_K
ROME = ZoneInfo("Europe/Rome")


def all_files() -> list[Path]:
    return cache.monitored_files(100000)


def file_span(path) -> tuple[float, float]:
    """Approximate data span of a daily file: from its name (the day) with 1 h of margin each side
    (files start a few minutes before midnight of the previous day)."""
    a = cache.date_key(path).replace(tzinfo=ROME).timestamp()
    return a - 3600, a + DAY_S + 3600


def files_in_period(t0: float, t1: float) -> list[Path]:
    return [p for p in all_files() if file_span(p)[1] > t0 and file_span(p)[0] < t1]


def data_end(path) -> float:
    """End of the data of a file: from its cached features if any, else midnight after its day."""
    for tone in ("tb_3C", "rk27_3A", "rk08_3A"):
        f = cache.load_tone(path, tone)
        if f is not None and len(f["t0"]):
            return float(f["t0"][-1]) + f["block_len"] / f["fs"]
    return file_span(path)[1] - 3600


def coverage(t0: float, t1: float, gap_s: float = 60.0) -> list[tuple[float, float, str]]:
    """Intervals of [t0, t1) actually covered by readable .gw data: (start, end, file name), from the
    cached features (row start times) or, if missing, the Rayleigh slices. Files without cache are skipped."""
    out = []
    for p in files_in_period(t0, t1):
        a = b = None
        for tone in cache.monitored_tones(p)[:3]:
            f = cache.load_tone(p, tone)
            if f is not None and len(f["t0"]):
                a = np.asarray(f["t0"], float)
                b = a + f["block_len"] / f["fs"]
                break
            r = cache.load_ray(p, tone)
            if r is not None and "sl_t0" in r and len(r["sl_t0"]):
                a, b = np.asarray(r["sl_t0"], float), np.asarray(r["sl_t1"], float)
                break
        if a is None:
            continue
        o = np.argsort(a)
        a, b = a[o], b[o]
        cut = np.flatnonzero(a[1:] - b[:-1] > gap_s) + 1
        for i, j in zip(np.r_[0, cut], np.r_[cut, len(a)]):
            lo, hi = max(a[i], t0), min(b[j - 1], t1)
            if hi > lo:
                out.append((float(lo), float(hi), p.name))
    return sorted(out)


def unread(t0: float, t1: float) -> list[tuple[float, float, str]]:
    """Files of the period that exist but are not read (today's / being written): their nominal day,
    up to now, clipped to [t0, t1)."""
    out = []
    for p in sorted(Path(settings.GW_DIR).glob("*.gw")):     # names only: these files are never opened
        try:
            if gw_handler.is_closed(p) or cache.date_key(p) == cache.dt.datetime.min:
                continue
        except FileNotFoundError:
            continue
        a, b = file_span(p)
        if not (b > t0 and a < t1):
            continue
        lo, hi = max(a + 3600, t0), min(b - 3600, t1, time.time())
        if hi > lo:
            out.append((lo, hi, p.name))
    return out


def default_period(hours: float = 24.0) -> tuple[float, float]:
    """Last `hours` of closed data (today's file is never read)."""
    files = all_files()
    if not files:
        now = time.time()
        return now - hours * 3600, now
    t1 = data_end(files[-1])
    return t1 - hours * 3600, t1


# ---------------------------------------------------------------- optimum-filter configuration
class OFConfig:
    """OF parameters from a CSV like the mode table (columns tone, LO_frequency, f_if_Hz, Gamma_Hz
    required; T_mK, valid optional). Rows per tone are chosen as in modes.reference_params (Gamma
    from 200 mK, f_if from 20 mK if the same line; a single row is used as it is).
    Tones not in the file keep the default parameters."""

    def __init__(self, path):
        self.path = Path(path)
        raw = self.path.read_bytes()
        self.hash = hashlib.sha1(raw).hexdigest()[:10]
        rows = []
        with open(self.path, newline="") as fh:
            for r in csv.DictReader(fh):
                if not r.get("tone"):
                    continue
                try:
                    rows.append({"tone": r["tone"].strip(), "T_mK": float(r.get("T_mK") or 0.0),
                                 "LO_frequency": float(r["LO_frequency"]), "f_if_Hz": float(r["f_if_Hz"]),
                                 "Gamma_Hz": float(r["Gamma_Hz"]),
                                 "valid": str(r.get("valid", "True")).strip() not in ("False", "0", "")})
                except (KeyError, ValueError) as e:
                    raise ValueError(f"{self.path.name}: bad row for {r.get('tone')}: {e}") from e
        if not rows:
            raise ValueError(f"{self.path.name}: no rows with tone, LO_frequency, f_if_Hz, Gamma_Hz")
        self.rows = rows
        self.tones = sorted({r["tone"] for r in rows})

    def params(self, tone: str, feats: dict | None) -> dict | None:
        ref = modes.reference_params(tone, self.rows)
        if ref is None:
            return None
        f_if = ref["f_if_Hz"]
        if feats is not None:                       # same mode if the LO was moved
            f_if = ref["LO_frequency"] + ref["f_if_Hz"] - feats["LO_frequency"]
        G = ref["Gamma_Hz"]
        return {"f_if": float(f_if), "tau": float(1 / (2 * np.pi * G)), "Gamma": float(G),
                "source": f"config {self.path.name}"}

    def cache_path(self, path, tone) -> Path:
        return cache._dir(path) / "of_custom" / self.hash / f"{tone}.of.npz"


def _load_custom(p: Path, path) -> dict | None:
    try:
        with np.load(p) as d:
            if json.loads(str(d["stamp"])) != cache.file_stamp(path, cache.OF_VERSION):
                return None
            out = {k: d[k] for k in d.files if k != "stamp"}
    except (OSError, ValueError, KeyError):
        return None
    for k in ("f_if", "tau"):
        out[k] = float(out[k])
    return out


def _ray(path, tone, progress):
    d = cache.load_ray(path, tone)
    if d is None or "sl_hist" not in d:
        progress(f"Rayleigh {tone}: reading {path.name} (not cached)")
        reader = cache.open_reader(path)
        if tone not in reader.get_tones_labels():
            return None
        cache.compute_missing(path, reader, tone, ("feat", "ray", "of"))
        d = cache.load_ray(path, tone)
    return d


def _of(path, tone, progress, config: OFConfig | None = None):
    if config is not None and tone in config.tones:
        p = config.cache_path(path, tone)
        d = _load_custom(p, path)
        if d is None:
            with cache.entry_lock(path, f"of_custom_{config.hash}_{tone}"):
                d = _load_custom(p, path)
                if d is None:
                    progress(f"OF (config {config.path.name}) {tone}: reading {path.name}")
                    reader = cache.open_reader(path)
                    if tone not in reader.get_tones_labels():
                        return None
                    params = config.params(tone, cache.load_tone(path, tone))
                    if params is None:
                        return None
                    dic, z = cache.read_tone(reader, tone)
                    res = cache.compute_of(dic, z, params)
                    del z
                    cache.save_npz(p, cache.file_stamp(path, cache.OF_VERSION), res)
                    d = _load_custom(p, path)
        return d
    d = cache.load_of(path, tone)
    if d is None:
        progress(f"optimum filter {tone}: reading {path.name} (not cached)")
        reader = cache.open_reader(path)
        if tone not in reader.get_tones_labels():
            return None
        cache.compute_missing(path, reader, tone, ("feat", "of"))
        d = cache.load_of(path, tone)
    return d


# ---------------------------------------------------------------- distributions over the period
def tone_period(tone, files, t0, t1, progress=print, config: OFConfig | None = None, keep=False) -> dict:
    """Raw and filtered distributions (with fits), OF events of one tone over [t0, t1]."""
    acc = {k: [np.zeros(len(EDGES) - 1, np.int64), 0, 0, 0.0] for k in ("raw", "filt")}
    snrs, walls, used, rays, params = [], [], [], [], None
    for p in files:
        r = _ray(p, tone, progress)
        o = _of(p, tone, progress, config)
        for key, d in (("raw", r), ("filt", o)):
            sm = gaussianity.sum_slices(d, t0, t1)
            if sm is not None:
                for i in range(4):
                    acc[key][i] = acc[key][i] + sm[i]
                if key == "raw":
                    used.append(p.name)
        if keep and r is not None:
            rays.append((p, r))
        if o is not None:
            params = {"f_if": o["f_if"], "tau": o["tau"], "source": str(o.get("source", ""))}
            if len(o["ev_snr"]):
                w, s, e = o["ev_wall"], o["ev_snr"], o["ev_edge"]
                m = (w >= t0) & (w < t1) & ~e.astype(bool)
                snrs += list(s[m])
                walls += list(w[m])
    out = {"tone": tone, "files": used, "hours": acc["raw"][3] / 3600, "n": acc["raw"][2],
           "raw": gaussianity.dist_summary(*acc["raw"][:3], tail_k=TAIL_K),
           "filt": gaussianity.dist_summary(*acc["filt"][:3], tail_k=TAIL_K), "of_params": params,
           "of_snr": np.array(snrs, float), "of_wall": np.array(walls, float)}
    if keep:
        out["rays"] = rays
    return out


def period_tones(files) -> list[str]:
    tones = []
    for p in files:
        tones += [t for t in cache.monitored_tones(p) if t not in tones]
    return tones


def summary(t0: float, t1: float, tones=None, progress=print, config: OFConfig | None = None,
            keep=False) -> tuple[list[dict], dict]:
    files = files_in_period(t0, t1)          # closed files only (monitored_files)
    if tones is None:
        tones = period_tones(files)
    rows = []
    for tone in tones:
        rows.append(tone_period(tone, files, t0, t1, progress, config, keep))
        progress(f"period: {tone}")
    return rows, {"files": [p.name for p in files], "t0": t0, "t1": t1,
                  "config": None if config is None else str(config.path)}
