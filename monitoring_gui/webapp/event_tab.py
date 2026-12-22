"""Event inspector (Analysis): every tone around one instant, in an interactive figure (WebAgg).

On top the coincidence map: the filtered SNR of all tones vs time, one block per crystal, rows sorted
by resonance frequency (f0 on the left axis, tone name on the right), cyan circles on the pulses
above the threshold. Below, the tones of one crystal: I, Q, |z| (units of the raw-noise sigma) and
the filtered |y| (SNR), each switchable; all panels share the time axis (toolbar zoom/pan).
Click a panel to select it (for the export); double-click a row of the map to show its crystal.

Data: bawmon.event.around (rows within +-120 s read, filter normalised on that stretch), computed as
a job (webapp.jobs). Export: one panel as PNG or txt, or everything (the view as shown, PNG + txt of
the map and of every tone) as a zip.

Ported from the GUI (repo sloppate, gui/src/monitor_gui.py: Event inspector, commit 391a55c).
"""
from __future__ import annotations

import datetime as dt
import io
import zipfile

import numpy as np
from matplotlib.figure import Figure

from bawmon import event

from . import webagg
from .common import GROUPS, MPL, group_color, group_of, order_tones, png, rome

TRACES = (("i", "I", "tab:blue"), ("q", "Q", "tab:orange"), ("z", "|z| raw", "0.55"), ("y", "filtered |y|", None))
ROW_PX = 260                        # height of a row of tone panels
LEFT_PX, RIGHT_PX = 120, 100        # margins: crystal + f0 label of the map on the left, tone names + colour bar on the right
DPI = 100


def run(job, t: float, pre: float, post: float, config) -> dict:
    n = [0]

    def prog(msg):
        n[0] += 1
        job.progress(n[0], None, msg)
    job.progress(0, 40, "reading ±120 s around the instant")
    data = event.around(t, pre, post, config, prog)
    cfg = None if config is None else config.path.name.split("_", 1)[-1]       # stored as <hash>_<name>
    return {"t": t, "pre": pre, "post": post, "cfg": cfg, "data": data}


def stamp(t: float) -> str:
    return (f"{rome(t):%a %d %b %Y %H:%M:%S.%f}"[:-3] +
            f" Rome ({dt.datetime.fromtimestamp(t, dt.timezone.utc):%H:%M:%S.%f}"[:-3] + " UTC)")


def peaks(res) -> dict:
    return {k: (float(np.nanmax(v["y"])) if np.isfinite(v["y"]).any() else 0.0) for k, v in res["data"].items()}


def default_crystal(res) -> str:
    pk = peaks(res)
    gs = [g for g in GROUPS if any(group_of(k) == g for k in pk)]
    return max(gs, key=lambda g: max(pk[k] for k in pk if group_of(k) == g)) if gs else GROUPS[0]


def summary(res) -> dict:
    """What the page shows next to the figure (JSON)."""
    pk = peaks(res)
    return {"t": res["t"], "stamp": stamp(res["t"]), "pre": res["pre"], "post": res["post"], "cfg": res["cfg"],
            "n_tones": len(res["data"]), "default_crystal": default_crystal(res) if res["data"] else None,
            "peaks": {k: round(v, 2) for k, v in pk.items()},
            "groups": [g for g in GROUPS if any(group_of(k) == g for k in res["data"])]}


# ---------------------------------------------------------------- drawing (ported from the GUI)
def map_groups(res) -> list:
    """[(crystal, tones sorted by resonance frequency)] for the coincidence map."""
    data = res["data"]
    out = []
    for g in GROUPS:
        ts = [k for k in data if group_of(k) == g]
        if ts:
            out.append((g, sorted(ts, key=lambda k: (np.nan_to_num(data[k].get("f0", np.nan), nan=np.inf), k))))
    return out


def grid(res):
    """Filtered SNR of every tone on a common time grid: (t, tones, matrix [tone, t]); map order."""
    data = res["data"]
    tones = [k for _, ts in map_groups(res) for k in ts]
    dt_s = min(float(np.median(np.diff(v["t"]))) for v in data.values() if v["t"].size > 1)
    tg = np.arange(-res["pre"], res["post"] + dt_s / 2, dt_s)
    M = np.full((len(tones), tg.size), np.nan)
    for k, tn in enumerate(tones):
        v = data[tn]
        if v["t"].size > 1:
            M[k] = np.interp(tg, v["t"], v["y"], left=np.nan, right=np.nan)
    return tg, tones, M


def plot_map(res, fig, spec, thr, cbar=True, sharex=None) -> list:
    """Coincidence map in `spec`: one block per crystal. Returns [(ax, twin, tones)]."""
    tg, tones, M = grid(res)
    groups = map_groups(res)
    vmax = max(thr * 1.5, float(np.nanmax(M)) if np.isfinite(M).any() else thr)
    sub = spec.subgridspec(len(groups), 2, height_ratios=[len(ts) + 0.6 for _, ts in groups], hspace=0.12,
                           width_ratios=[1, 0.012], wspace=0.14)         # last column: colour bar
    out, i0, im = [], 0, None
    for gi, (g, ts) in enumerate(groups):
        m = M[i0:i0 + len(ts)]
        i0 += len(ts)
        ax = fig.add_subplot(sub[gi, 0], sharex=sharex)
        sharex = sharex or ax
        im = ax.imshow(m, aspect="auto", interpolation="nearest", cmap="magma", vmin=0, vmax=vmax,
                       extent=(tg[0], tg[-1], len(ts) - 0.5, -0.5))
        col = group_color(g)
        f0 = [res["data"][k].get("f0", np.nan) for k in ts]
        ax.set_yticks(range(len(ts)))
        ax.set_yticklabels([f"{f / 1e6:.4f}" if np.isfinite(f) else "?" for f in f0], fontsize=8)
        ax.set_ylabel(f"{g}\nf₀ (MHz)", fontsize=10, color=col, fontweight="bold")
        tw = ax.twinx()
        tw.set_ylim(ax.get_ylim())
        tw.set_yticks(range(len(ts)))
        tw.set_yticklabels([k.split("_", 1)[1] if k.startswith(g + "_") else k for k in ts], fontsize=8, color=col)
        for k, tn in enumerate(ts):                     # peaks above threshold: one marker per pulse
            above = np.nan_to_num(m[k]) > thr
            if not above.any():
                continue
            edges = np.flatnonzero(np.diff(np.r_[0, above.astype(int), 0]))
            runs = [[a, b] for a, b in zip(edges[::2], edges[1::2])]
            gap = max(res["data"][tn]["tau"], 0.2) / (tg[1] - tg[0])    # crossings closer than tau: one pulse
            merged = [runs[0]]
            for a, b in runs[1:]:
                if a - merged[-1][1] < gap:
                    merged[-1][1] = b
                else:
                    merged.append([a, b])
            for a, b in merged:
                j = a + int(np.nanargmax(m[k, a:b]))
                ax.plot(tg[j], k, marker="o", ms=7, mfc="none", mec="cyan", mew=1.5)
        ax.axvline(0, color="white", ls="--", lw=0.8)
        ax.set_xlim(tg[0], tg[-1])
        last = gi == len(groups) - 1
        ax.tick_params(labelbottom=last)
        if last:
            ax.set_xlabel("time from the chosen instant (s)", fontsize=10)
        if gi == 0:
            ax.set_title(f"coincidence map: filtered SNR of all tones, sorted by frequency   "
                         f"(cyan circles: pulses > SNR {thr:g}; double-click a row: its crystal)", fontsize=11)
        out.append((ax, tw, ts))
    if cbar and im is not None:
        fig.colorbar(im, cax=fig.add_subplot(sub[:, 1])).set_label("filtered SNR", fontsize=9)
    return out


def plot_tone(res, ax, tn, thr, show, ylim=None, legend=False):
    v = res["data"][tn]
    col = group_color(tn)
    for k, lab, c in TRACES:
        if k in show:
            ax.plot(v["t"], v[k], color=c or col, lw=1.3 if k == "y" else 0.7, label=lab)
    if "y" in show:
        ax.axhline(thr, color="r", ls=":", lw=1)
    ax.axvline(0, color="k", lw=0.6)
    ax.set_xlim(-res["pre"], res["post"])
    if ylim:
        ax.set_ylim(*ylim)
    ax.grid(alpha=0.5, linestyle="dashed")
    ax.tick_params(labelsize=9, labelbottom=True, labelleft=True)
    pk = peaks(res)[tn]
    hit = pk > thr
    ax.set_title(f"{tn}   max SNR {pk:.1f}", fontsize=11, color="red" if hit else "black",
                 fontweight="bold" if hit else "normal")
    ax.set_xlabel("time from the chosen instant (s)", fontsize=10)
    ax.set_ylabel("units of σ  /  SNR", fontsize=10)
    if legend:
        ax.legend(fontsize=8, loc="upper right", ncol=2)


def ylim_of(res, tones, show, thr):
    keys = [k for k, _, _ in TRACES if k in show]
    if not keys or not tones:
        return None
    data = res["data"]
    hi = max(float(np.nanmax(np.abs(data[tn][k]))) for tn in tones for k in keys) * 1.08
    lo = -hi if ("i" in keys or "q" in keys) else 0.0
    return lo, max(hi, thr * 1.08 if "y" in keys else hi)


# ---------------------------------------------------------------- the interactive view
class EventView:
    """One open Event inspector (one per page): the figure and its display state."""

    def __init__(self, vid: str, job_id: str, res: dict):
        self.ia = webagg.Interactive(vid, DPI)
        self.ia.view = self
        self.ia.name = tag(res)                     # file name of the toolbar download
        self.job_id, self.res = job_id, res
        self.crystal = default_crystal(res)
        self.show = {"z", "y"}
        self.map = True
        self.thr = 5.0
        self.width = 1400
        self.sel = None
        self.axes: dict = {}
        self.maprows: dict = {}
        self.ia.canvas.mpl_connect("button_press_event", self._click)

    def state(self) -> dict:
        pk = peaks(self.res)
        n_hit = {g: sum(1 for k, p in pk.items() if group_of(k) == g and p > self.thr) for g in GROUPS}
        return {"vid": self.ia.vid, "job": self.job_id, "crystal": self.crystal, "show": sorted(self.show),
                "map": self.map, "thr": self.thr, "sel": self.sel, "n_hit": {g: n for g, n in n_hit.items() if n}}

    def redraw(self):
        res, thr, fig = self.res, self.thr, self.ia.figure
        with self.ia.lock:
            fig.clear()
            self.axes, self.maprows = {}, {}
            data, g = res["data"], self.crystal
            tones = order_tones([k for k in data if group_of(k) == g])
            ncol = 3
            nrow = int(np.ceil(len(tones) / ncol)) if tones else 0
            mh = max(1.2, len(data) / 16) if self.map else 0        # map height in units of a tone row
            hpx = max((mh + nrow) * ROW_PX + 90, 200)
            fig.set_size_inches(self.width / DPI, hpx / DPI)
            if not data:
                fig.text(0.5, 0.5, "no readable data at this time (today's file, or not in the data)",
                         ha="center", color="gray")
            else:
                gs = fig.add_gridspec(int(self.map) + nrow, ncol,
                                      height_ratios=([mh] if self.map else []) + [1] * nrow,
                                      left=LEFT_PX / self.width, right=1 - RIGHT_PX / self.width, bottom=55 / hpx,
                                      top=1 - 60 / hpx, hspace=0.55, wspace=0.18)
                sharex = None
                if self.map:
                    for ax, tw, ts in plot_map(res, fig, gs[0, :], thr):
                        for a in (ax, tw):
                            self.axes[a] = "map"
                            self.maprows[a] = ts
                        sharex = sharex or ax
                ylim = ylim_of(res, tones, self.show, thr)
                for k, tn in enumerate(tones):
                    ax = fig.add_subplot(gs[int(self.map) + k // ncol, k % ncol], sharex=sharex)
                    sharex = sharex or ax
                    plot_tone(res, ax, tn, thr, self.show, ylim, legend=k == 0)
                    self.axes[ax] = tn
                self._highlight()
                fig.suptitle(stamp(res["t"]) + (f"   —   OF config {res['cfg']}" if res["cfg"] else ""),
                             fontsize=12, y=1 - 12 / hpx, va="top")
            self.ia.resize_to_figure()
            self.ia.canvas.draw_idle()
        self.ia.send("bawstate", state=self.state())

    def _click(self, ev):
        if ev.inaxes is None or ev.inaxes not in self.axes:
            return
        name = self.axes[ev.inaxes]
        if name == "map" and ev.dblclick and ev.ydata is not None:      # double-click a row: its crystal
            tones = self.maprows.get(ev.inaxes, [])
            k = int(round(ev.ydata))
            if 0 <= k < len(tones):
                self.crystal = group_of(tones[k])
                self.sel = tones[k]
                self.redraw()
            return
        self.sel = name
        self._highlight()
        self.ia.canvas.draw_idle()
        self.ia.send("bawstate", state=self.state())

    def _highlight(self):
        for ax, name in self.axes.items():
            on = name == self.sel
            for sp in ax.spines.values():
                sp.set_edgecolor("red" if on else "black")
                sp.set_linewidth(2.5 if on else 0.8)


# ---------------------------------------------------------------- export
def tag(res) -> str:
    return f"event_{rome(res['t']):%y%m%d_%H%M%S}"


def panel_png(res, name, thr, show) -> bytes:
    """A stand-alone figure of one panel (a tone or the map)."""
    with MPL:
        if name == "map":
            fig = Figure(figsize=(14, max(5, len(res["data"]) * 0.22)), dpi=120)
            plot_map(res, fig, fig.add_gridspec(1, 1)[0], thr)
        else:
            fig = Figure(figsize=(10, 4.5), dpi=120)
            plot_tone(res, fig.add_subplot(), name, thr, show, legend=True)
        fig.suptitle(stamp(res["t"]) + (f"   OF config {res['cfg']}" if res["cfg"] else ""), fontsize=10)
        fig.tight_layout()
        return png(fig)


def panel_txt(res, name) -> str:
    head = [f"BAW event export, instant {stamp(res['t'])}, epoch {res['t']:.3f} s",
            f"OF parameters: {res['cfg'] or 'default (day fit / mode table)'}"]
    buf = io.StringIO()
    if name == "map":
        tg, tones, M = grid(res)
        head += ["filtered SNR (local normalisation) of every tone on a common time grid (NaN: no data)",
                 "f0 (MHz) of the columns: " + " ".join(f"{res['data'][k].get('f0', np.nan) / 1e6:.4f}" for k in tones),
                 "columns: t_rel_s " + " ".join(tones)]
        np.savetxt(buf, np.column_stack([tg, M.T]), fmt="%.6g", header="\n".join(head))
        return buf.getvalue()
    v = res["data"][name]
    head += [f"tone {name}, file {v['file']}, f_if {v['f_if']:.4f} Hz, tau {v['tau']:.4f} s, "
             f"sigma (raw noise, I or Q) {v['sigma_V']:.6g} V",
             "I, Q (DC removed), |z| in units of sigma; filtered |y| in SNR (NaN within one filter length "
             "of the read edges)",
             "columns: t_rel_s t_epoch_s I_sigma Q_sigma absz_sigma filtered_snr"]
    np.savetxt(buf, np.column_stack([v["t"], v["t"] + res["t"], v["i"], v["q"], v["z"], v["y"]]),
               fmt=["%.6f", "%.6f", "%.6g", "%.6g", "%.6g", "%.6g"], header="\n".join(head))
    return buf.getvalue()


def zip_all(res, view: EventView | None, thr, show) -> bytes:
    """The view as shown (if any), PNG + txt of the map and of every tone."""
    buf = io.BytesIO()
    base = tag(res)
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        if view is not None:
            b = io.BytesIO()
            with view.ia.lock:
                view.ia.figure.savefig(b, format="png")
            z.writestr(f"{base}/{view.crystal}_as_shown.png", b.getvalue())
        for name in ["map"] + order_tones(list(res["data"])):
            z.writestr(f"{base}/{name}.png", panel_png(res, name, thr, show))
            z.writestr(f"{base}/{name}.txt", panel_txt(res, name))
    return buf.getvalue()
