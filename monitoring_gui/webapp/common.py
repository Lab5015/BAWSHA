"""Helpers shared by the tabs: tone groups and order, colours, Rome time, PNG output, file stamps."""
from __future__ import annotations

import datetime as dt
import io
import threading
from pathlib import Path
from zoneinfo import ZoneInfo

import matplotlib.dates as mdates
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

from analysis import tones as tonenames

ROME = ZoneInfo("Europe/Rome")
GROUPS = list(tonenames.CRYSTALS) + ["other"]
DAY_COLORS = ["tab:blue", "tab:orange", "tab:green", "tab:purple", "tab:brown", "tab:pink", "tab:olive"]
FIT_FMIN, FIT_FMAX = 1.0, 90.0      # search band for the strongest peak above the LO
MPL = threading.Lock()              # matplotlib is not guaranteed thread-safe: one PNG drawing at a time


def group_of(tone: str) -> str:
    c = tonenames.parse_tone(tone)["crystal"]
    return c if c in tonenames.CRYSTALS else "other"


def group_color(tone_or_group: str) -> str:
    g = tone_or_group if tone_or_group in GROUPS else group_of(tone_or_group)
    return DAY_COLORS[GROUPS.index(g) % len(DAY_COLORS)]


def order_tones(tones) -> list[str]:
    """Tones grouped by crystal (GROUPS order), original order inside a crystal."""
    tones = list(tones)
    return [t for g in GROUPS for t in tones if group_of(t) == g]


def rome(ts: float) -> dt.datetime:
    return dt.datetime.fromtimestamp(ts, ROME)


def fmt_date_axis(ax, maxticks=None):
    loc = mdates.AutoDateLocator(tz=ROME, maxticks=maxticks) if maxticks else mdates.AutoDateLocator(tz=ROME)
    ax.xaxis.set_major_locator(loc)
    ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(loc, tz=ROME))


def stamp(path: Path) -> tuple:
    st = path.stat()
    return path.name, st.st_size, st.st_mtime


def png(fig) -> bytes:
    buf = io.BytesIO()
    FigureCanvasAgg(fig).print_png(buf)
    return buf.getvalue()


def message_png(text: str, size=(5.6, 2.0), title: str | None = None) -> bytes:
    """A PNG with only a grey message (no data, not computed yet, errors)."""
    with MPL:
        fig = Figure(figsize=size, dpi=100)
        ax = fig.add_subplot()
        ax.text(0.5, 0.5, text, ha="center", va="center", color="gray", fontsize=11, wrap=True,
                transform=ax.transAxes)
        if title:
            ax.set_title(title, fontsize=11)
        ax.set_xticks([])
        ax.set_yticks([])
        return png(fig)


def short_files(names) -> str:
    names = list(names)
    if not names:
        return "none"
    if len(names) <= 3:
        return ", ".join(names)
    return f"{len(names)} ({names[0]} … {names[-1]})"
