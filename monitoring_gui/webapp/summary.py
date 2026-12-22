"""Summary table (Analysis): one row per tone over a time period, from bawmon.period.summary.

Per tone: tail ratios obs/exp at 3 and 5 sigma of the raw |z| and of the optimum-filtered |y|
(sigma from a Rayleigh fit of each distribution over the period), with the Poisson p of the
filtered tails, and the optimum-filter events of the period. The thresholds of the flags (red
cells) are applied by the page, so changing them needs no new computation: a filtered tail is
flagged when its ratio is outside [1/x, x] AND its Poisson p is below p_max
(analysis.gaussianity.is_flag); an OF event when its SNR is above the chosen threshold.

The period is computed as a job (webapp.jobs): entries missing from the cache are computed from
the raw files (slow) and cached, as in the GUI. The job keeps the full rows (histograms included,
used by the Rayleigh tab); the page gets to_json(result). The job key includes the files of the
period with their size and modification time, so a period is recomputed when a new file closes in it.
The optimum-filter parameters are the default ones or those of an uploaded config file (ofconfig).
"""
from __future__ import annotations

import datetime as dt
import math
from zoneinfo import ZoneInfo

from analysis import gaussianity, of as aof
from bawmon import period

from .common import GROUPS, group_of, stamp

ROME = ZoneInfo("Europe/Rome")
MAX_DAYS = 31                       # longest period accepted (uncached days are read from the raw files)
DIST_KEYS = ("s", "n", "c3", "e3", "r3", "p3", "c5", "e5", "r5", "p5")
DEFAULTS = {"snr": 5.0, "ratio": gaussianity.TAIL_FLAG, "p_max": 1e-3, "snr_min": aof.EVENT_SNR}


def parse_time(text: str) -> float:
    """'YYYY-MM-DD HH:MM' (Rome time) -> unix s."""
    return dt.datetime.strptime(text.strip(), "%Y-%m-%d %H:%M").replace(tzinfo=ROME).timestamp()


def fmt_time(t: float) -> str:
    return f"{dt.datetime.fromtimestamp(t, ROME):%Y-%m-%d %H:%M}"


def default_period() -> dict:
    t0, t1 = period.default_period()
    t1 = 60 * math.floor(t1 / 60)           # on the minute: the strings shown give back the same period
    t0 = t1 - 24 * 3600
    return {"t0": t0, "t1": t1, "from": fmt_time(t0), "to": fmt_time(t1)}


def check_period(t0: float, t1: float):
    if t1 <= t0:
        raise ValueError("'to' must be after 'from'")
    if t1 - t0 > MAX_DAYS * 86400:
        raise ValueError(f"period longer than {MAX_DAYS} days")


def period_key(t0: float, t1: float, config=None) -> tuple:
    """Inputs of every period computation: the period, its files (with stamps), the OF config."""
    files = period.files_in_period(t0, t1)
    return (round(t0), round(t1), tuple(stamp(p) for p in files), None if config is None else config.hash)


def _num(x):
    x = float(x)
    return x if math.isfinite(x) else None


def run(job, t0: float, t1: float, config=None) -> dict:
    files = period.files_in_period(t0, t1)
    tones = period.period_tones(files)
    tones = [t for g in GROUPS for t in tones if group_of(t) == g]       # grouped by crystal
    n_done = [0]
    job.progress(0, len(tones), f"{len(files)} file(s), {len(tones)} tone(s)")

    def prog(msg: str):
        if msg.startswith("period:"):
            n_done[0] += 1
            job.progress(n_done[0], None, msg.split(":", 1)[1].strip() + " done")
        else:
            job.progress(None, None, msg)

    rows, info = period.summary(t0, t1, tones=tones, progress=prog, config=config)
    return {"t0": t0, "t1": t1, "rows": rows, "info": info,
            "cfg": None if config is None else config.path.name.split("_", 1)[-1],
            "computed": fmt_time(dt.datetime.now(ROME).timestamp())}


def to_json(res: dict) -> dict:
    out = []
    for d in res["rows"]:
        out.append({
            "tone": d["tone"], "crystal": group_of(d["tone"]), "files": d["files"], "hours": _num(d["hours"]),
            "n": int(d["n"]),
            "raw": {k: _num(d["raw"][k]) for k in DIST_KEYS},
            "filt": {k: _num(d["filt"][k]) for k in DIST_KEYS},
            "of_snr": [round(float(x), 3) for x in d["of_snr"]],
            "of_wall": [round(float(x), 3) for x in d["of_wall"]],
            "of_params": None if d["of_params"] is None else {
                "f_if": _num(d["of_params"]["f_if"]), "tau": _num(d["of_params"]["tau"]),
                "source": d["of_params"]["source"]},
        })
    t0, t1 = res["t0"], res["t1"]
    return {"t0": t0, "t1": t1, "from": fmt_time(t0), "to": fmt_time(t1), "files": res["info"]["files"],
            "config": res["cfg"], "rows": out, "defaults": DEFAULTS, "computed": res["computed"]}


def period_info(t0: float, t1: float) -> dict:
    """Banner of the Analysis window: the period, its length and files."""
    files = period.files_in_period(t0, t1)
    return {"t0": t0, "t1": t1, "from": fmt_time(t0), "to": fmt_time(t1), "hours": (t1 - t0) / 3600,
            "files": [p.name for p in files],
            "covered_h": sum(b - a for a, b, _ in period.coverage(t0, t1)) / 3600,
            "unread": [n for _, _, n in period.unread(t0, t1)]}
