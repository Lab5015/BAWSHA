"""Cryostat panel of the banner: mixing-chamber and cold-plate temperatures of the days shown (Data
quality) or of the Analysis period, from the Grafana of olaf (bawmon.cryo, read only, 1-min averages).
In the Analysis window the part of the period covered by readable .gw data is shaded green (grey:
today's file, not read).

Ported from the GUI (repo sloppate, gui/src/monitor_gui.py: draw_cryo, _cryo_plot, commit 391a55c).
"""
from __future__ import annotations

import time

import matplotlib.ticker as mticker
import numpy as np
from matplotlib.figure import Figure

from bawmon import cryo, period

from . import timeaxis
from .common import MPL, png, stamp
from .jobs import Memo
from .overview import day_ranges

SIZE = (6.6, 1.6)
_SERIES = Memo(64)                  # (t0, t1) of a period -> DataFrame (days: cached on disk by bawmon.cryo)
_PNG = Memo(100)


def _message(text: str) -> bytes:
    with MPL:
        fig = Figure(figsize=SIZE, dpi=100)
        ax = fig.add_subplot()
        ax.text(0.5, 0.5, text, ha="center", va="center", color="gray", fontsize=9, transform=ax.transAxes)
        ax.set_xticks([])
        ax.set_yticks([])
        fig.subplots_adjust(0.01, 0.02, 0.99, 0.98)
        return png(fig)


def days_png(files) -> bytes:
    """Temperatures over the days shown (closed files: the series are cached on disk)."""
    if not files:
        return _message("cryostat T: no day loaded yet")
    key = ("days", tuple(stamp(p) for p in files))
    return _try(lambda: _PNG.get(key, lambda: _days(files)))


def _days(files):
    ranges = day_ranges(files)
    if not ranges:
        return _message("cryostat T: days not cached yet")
    dfs = [cryo.day_series(p, a, b) for p, a, b in ranges]
    return _plot([(a, b) for _, a, b in ranges], dfs)


def period_png(t0: float, t1: float) -> bytes:
    """Temperatures over the Analysis period, with its .gw coverage."""
    key = ("period", round(t0), round(t1), tuple(stamp(p) for p in period.files_in_period(t0, t1)))
    if t1 > time.time() - 600:          # still going on: do not keep
        return _try(lambda: _period(t0, t1))
    return _try(lambda: _PNG.get(key, lambda: _period(t0, t1)))


def _period(t0, t1):
    df = _SERIES.get((round(t0), round(t1)), lambda: cryo.fetch(t0, t1))
    return _plot([(t0, t1)], [df], (period.coverage(t0, t1), period.unread(t0, t1)))


def _try(fn) -> bytes:
    """fn() or, on error, a message (not kept: the next request tries again)."""
    try:
        return fn()
    except Exception as e:              # network, credentials, Grafana down: say so in the panel
        return _message(f"cryostat T not available: {type(e).__name__}: {e}"[:110])


def _plot(ranges, dfs, cov=None) -> bytes:
    t = np.concatenate([d.index.to_numpy(float) for d in dfs]) if dfs else np.array([])
    if not len(t):
        return _message("cryostat T: no Grafana data for this time")
    with MPL:
        fig = Figure(figsize=SIZE, dpi=100)
        ax = fig.add_subplot()
        ax2 = ax.twinx()
        gax = timeaxis.GapAxis(ranges)
        for a, key, col in ((ax, "mc", "C0"), (ax2, "cp", "C3")):
            y = np.concatenate([d[key].to_numpy(float) for d in dfs]) * 1e3
            a.plot(*gax.with_breaks(t, y), color=col, lw=1.0)
            ok = y[np.isfinite(y) & (y > 0)]
            if len(ok) and ok.max() / ok.min() > 3:
                a.set_yscale("log")
                a.yaxis.set_major_formatter(mticker.FuncFormatter(lambda v, _: f"{v:g}"))
                a.yaxis.set_minor_formatter(mticker.NullFormatter())
            elif len(ok):
                # not too zoomed: at least +-1.25 % of the median (15 mK -> 14.8-15.2) or 5 rms in total,
                # and always all the data
                med = np.median(ok)
                half = max(0.0125 * med, 2.5 * np.std(ok), 1.1 * np.max(np.abs(ok - med)))
                a.set_ylim(med - half, med + half)
                a.yaxis.set_major_formatter(mticker.FuncFormatter(lambda v, _: f"{v:g}"))
            a.set_ylabel("mixing chamber\nT MC [mK]" if key == "mc" else "T CP [mK]\ncold plate", color=col, fontsize=8)
            a.tick_params(axis="y", colors=col, labelsize=7)
        gax.setup(ax, nticks=6, label=False, fontsize=7)
        ax.tick_params(axis="x", labelsize=7)
        ax.grid(alpha=0.6, linestyle="dashed")
        ax.set_title("OLAF temperatures", fontsize=9, fontweight="bold")
        if cov is not None:                 # Analysis: .gw data coverage of the period
            (a0, a1), (covered, skip) = ranges[0], cov
            for lo, hi, _ in skip:          # today's file: exists, never read
                ax.axvspan(gax.x(lo), gax.x(hi), ymin=0, ymax=0.07, color="0.6", alpha=0.8, lw=0)
            for lo, hi, _ in covered:
                ax.axvspan(gax.x(lo), gax.x(hi), color="tab:green", alpha=0.12, lw=0)
                ax.axvspan(gax.x(lo), gax.x(hi), ymin=0, ymax=0.07, color="tab:green", alpha=0.8, lw=0)
            got = sum(hi - lo for lo, hi, _ in covered)
            ax.set_title(f".gw data {got / 3600:.1f}/{(a1 - a0) / 3600:.0f} h" + (" · grey: today" if skip else ""),
                         fontsize=7, loc="left", color="green" if got > 0.98 * (a1 - a0) else "#d00000")
        ax.set_title("1-min avg", fontsize=7, loc="right", color="gray")
        fig.subplots_adjust(left=0.13, right=0.86, bottom=0.25, top=0.85)
        return png(fig)
