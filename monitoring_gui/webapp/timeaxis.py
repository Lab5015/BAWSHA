"""Time axis with compressed gaps, for days that are not consecutive.

Data segments separated by more than `max_gap` seconds are drawn next to each other,
with a hatched band of fixed width (not to scale) marking the gap and its duration.
x is in hours; tick labels are wall-clock times (Europe/Rome).

    gax = GapAxis([(t_start, t_end), ...])     # unix times, e.g. one pair per day
    ax.plot(gax.x(t), y)
    for sl in gax.runs(t): ax.pcolormesh(gax.x(t[sl]), f, Z[:, sl], shading="nearest")
    gax.setup(ax)                               # ticks, labels, gap bands, x limits

Ported unchanged from the BAW monitor GUI (repo sloppate, gui/src/timeaxis.py, commit 391a55c).
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import matplotlib.dates as mdates
import matplotlib.ticker as mticker
import matplotlib.transforms as mtransforms
import numpy as np

ROME = ZoneInfo("Europe/Rome")
MAX_GAP_S = 3 * 3600          # shorter interruptions are drawn to scale
GAP_FRAC = 0.04               # drawn width of a gap, as a fraction of the total data span


class GapAxis:
    def __init__(self, ranges, max_gap: float = MAX_GAP_S, gap_frac: float = GAP_FRAC):
        rs = sorted((float(a), float(b)) for a, b in ranges if np.isfinite(a) and np.isfinite(b))
        if not rs:
            rs = [(0.0, 3600.0)]
        segs = [list(rs[0])]
        for a, b in rs[1:]:
            if a - segs[-1][1] <= max_gap:
                segs[-1][1] = max(segs[-1][1], b)
            else:
                segs.append([a, b])
        self.max_gap = max_gap
        span_h = sum(b - a for a, b in segs) / 3600
        self.gap_h = max(gap_frac * span_h, 0.2)
        self.segs = []                  # (t_start, t_end, x_start) per segment
        x = 0.0
        for a, b in segs:
            self.segs.append((a, b, x))
            x += (b - a) / 3600 + self.gap_h
        self.gaps = [(self.segs[k][1], self.segs[k + 1][0]) for k in range(len(self.segs) - 1)]

    @classmethod
    def from_times(cls, *ts, max_gap: float = MAX_GAP_S, **kw) -> "GapAxis":
        """From one or more arrays of sample times (split wherever they jump by more than max_gap)."""
        t = np.sort(np.concatenate([np.asarray(x, float).ravel() for x in ts if len(x)])) if ts else np.array([])
        if not len(t):
            return cls([], max_gap=max_gap, **kw)
        cut = np.nonzero(np.diff(t) > max_gap)[0]
        starts = np.r_[t[0], t[cut + 1]]
        ends = np.r_[t[cut], t[-1]]
        return cls(list(zip(starts, ends)), max_gap=max_gap, **kw)

    # ------------------------------------------------------------ mapping
    def _seg_index(self, t):
        starts = np.array([s[0] for s in self.segs])
        return np.clip(np.searchsorted(starts, t, side="right") - 1, 0, len(self.segs) - 1)

    def x(self, t):
        """unix time(s) -> x (hours on the compressed axis)."""
        t = np.asarray(t, dtype=float)
        k = self._seg_index(t)
        a = np.array([s[0] for s in self.segs])[k]
        x0 = np.array([s[2] for s in self.segs])[k]
        return x0 + (t - a) / 3600

    def t(self, x):
        """x -> unix time (inside a gap: clipped to the end of the segment before it)."""
        x = np.asarray(x, dtype=float)
        x0 = np.array([s[2] for s in self.segs])
        k = np.clip(np.searchsorted(x0, x, side="right") - 1, 0, len(self.segs) - 1)
        a, b = np.array([s[0] for s in self.segs])[k], np.array([s[1] for s in self.segs])[k]
        return np.minimum(a + (x - x0[k]) * 3600, b)

    def runs(self, t) -> list[slice]:
        """Index ranges of sorted times t with no gap longer than max_gap (draw meshes per run)."""
        t = np.asarray(t, dtype=float)
        if len(t) == 0:
            return []
        cut = np.nonzero(np.diff(t) > self.max_gap)[0] + 1
        edges = [0, *cut.tolist(), len(t)]
        return [slice(a, b) for a, b in zip(edges[:-1], edges[1:])]

    def with_breaks(self, t, y):
        """x, y with NaN inserted at gaps (so lines are not drawn across them)."""
        t, y = np.asarray(t, float), np.asarray(y, float)
        o = np.argsort(t, kind="stable")
        t, y = t[o], y[o]
        xs, ys = [], []
        for sl in self.runs(t):
            xs += [self.x(t[sl]), [np.nan]]
            ys += [y[sl], [np.nan]]
        return (np.concatenate(xs), np.concatenate(ys)) if xs else (t, y)

    @property
    def xlim(self):
        a, b, x0 = self.segs[-1]
        return self.segs[0][2], x0 + (b - a) / 3600

    # ------------------------------------------------------------ drawing
    def setup(self, ax, nticks: int = 6, label: bool = True, fontsize: float = 9):
        ax.xaxis.set_major_locator(_GapLocator(self, nticks))
        ax.xaxis.set_major_formatter(_GapFormatter(self))
        ax.set_xlim(*self.xlim)
        trans = mtransforms.blended_transform_factory(ax.transData, ax.transAxes)
        for (a, b), (s_start, s_end, x0), nxt in zip(self.gaps, self.segs[:-1], self.segs[1:]):
            xa, xb = x0 + (s_end - s_start) / 3600, nxt[2]
            ax.axvspan(xa, xb, facecolor="0.88", edgecolor="0.55", hatch="//", lw=0, zorder=5)
            for xv in (xa, xb):
                ax.axvline(xv, color="0.3", lw=0.8, ls=(0, (2, 2)), zorder=6)
            if label:
                ax.text(0.5 * (xa + xb), 0.5, f"gap {_fmt_dur(b - a)}", transform=trans, rotation=90,
                        ha="center", va="center", fontsize=fontsize - 1, color="0.2", zorder=7,
                        bbox=dict(boxstyle="round,pad=0.1", fc="white", ec="none", alpha=0.8))


def _fmt_dur(s: float) -> str:
    return f"{s / 86400:.1f} d" if s >= 86400 else f"{s / 3600:.1f} h"


class _GapLocator(mticker.Locator):
    """Nice wall-clock ticks inside each visible segment, never inside a gap."""

    def __init__(self, gax: GapAxis, nticks: int):
        self.gax, self.nticks = gax, nticks

    def __call__(self):
        lo, hi = self.axis.get_view_interval()
        return self.tick_values(lo, hi)

    def tick_values(self, vmin, vmax):
        g = self.gax
        vis = []
        for a, b, x0 in g.segs:
            xa, xb = max(x0, vmin), min(x0 + (b - a) / 3600, vmax)
            if xb > xa:
                vis.append((a + (xa - x0) * 3600, a + (xb - x0) * 3600))
        tot = sum(b - a for a, b in vis) or 1.0
        out = []
        for a, b in vis:
            n = max(1, int(round(self.nticks * (b - a) / tot)))
            loc = mdates.AutoDateLocator(tz=ROME, minticks=max(1, n // 2), maxticks=n + 1)
            ticks = loc.tick_values(dt.datetime.fromtimestamp(a, ROME), dt.datetime.fromtimestamp(b, ROME))
            ts = [mdates.num2date(v).timestamp() for v in ticks]
            out += [g.x(t) for t in ts if a <= t <= b]
        return np.array(out, dtype=float)


class _GapFormatter(mticker.Formatter):
    """HH:MM, with the date under the first tick of each day / segment."""

    def __init__(self, gax: GapAxis):
        self.gax = gax

    def __call__(self, x, pos=None):
        return dt.datetime.fromtimestamp(float(self.gax.t(x)), ROME).strftime("%H:%M\n%d %b")

    def format_ticks(self, values):
        out, prev = [], None
        for x in values:
            d = dt.datetime.fromtimestamp(float(self.gax.t(x)), ROME)
            seg = int(self.gax._seg_index(float(self.gax.t(x))))
            first = prev is None or prev != (d.date(), seg)
            out.append(d.strftime("%H:%M\n%d %b" if first else "%H:%M"))
            prev = (d.date(), seg)
        return out
