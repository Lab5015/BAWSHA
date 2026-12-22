"""Analysis tabs on the period, besides the Summary table and the Event inspector:

  Rayleigh       per tone, survival of the raw |z| (grey) and filtered |y| (colour) over the period, each
                 in units of its fitted sigma, vs exp(-x^2/2), with a close-up of the tail; drawn from the
                 rows of the Summary job (no new computation). Per tone, the loudest raw samples of the
                 period (I, Q, |z| around each, from the cached Rayleigh entries).
  Filtered (OF)  every optimum-filter event of the period above a threshold (raised to keep at most N
                 panels), with the filtered |y| and raw |z| around it; clicking one opens the Event
                 inspector at its time. A job (OF entries of every file of the period).

Ported from the GUI (repo sloppate, gui/src/monitor_gui.py, commit 391a55c).
"""
from __future__ import annotations

import numpy as np
from matplotlib.figure import Figure

from analysis import gaussianity, of as aof, tones as tonenames
from bawmon import cache, period

from .common import DAY_COLORS, GROUPS, MPL, group_color, group_of, order_tones, png, rome

RAY_INSET_X0 = 4.5                  # the inset shows x from here on
OF_SORTS = ("absolute time", "SNR", "tone", "mode family", "crystal")


# ================================================================ Rayleigh
def ray_png(row: dict, info: dict, ratio: float, p_max: float) -> bytes:
    edges = period.EDGES[:-1]
    col_f = DAY_COLORS[0]
    with MPL:
        fig = Figure(figsize=(5.6, 4.6), dpi=100, layout="constrained")
        ax = fig.add_subplot()
        ins = ax.inset_axes([0.56, 0.56, 0.42, 0.38])
        xr, nmin = 7.5, None
        for key, c in (("raw", "0.45"), ("filt", col_f)):
            q = row[key]
            if not q["n"] or not np.isfinite(q["s"]):
                continue
            above = np.cumsum(q["hist"][::-1])[::-1] + q["over"]
            x, S = edges / q["s"], above / q["n"]
            m = above > 0
            ax.semilogy(x[m], S[m], ".", ms=1.5, color=c)
            tail = m & (x >= RAY_INSET_X0)
            ins.semilogy(x[tail], S[tail], ".", ms=2.5, color=c)
            xr = max(xr, float(x[m][-1]) + 0.3) if m.any() else xr
            nmin = q["n"] if nmin is None else min(nmin, q["n"])
        xx = np.linspace(0, xr, 400)
        ax.semilogy(xx, np.exp(-xx ** 2 / 2), "k--", lw=1)
        xt = xx[xx >= RAY_INSET_X0]
        ins.semilogy(xt, np.exp(-xt ** 2 / 2), "k--", lw=1)
        for a in (ax, ins):
            a.grid(alpha=0.5, linestyle="dashed")
        ax.set_xlim(0, xr)
        ax.set_ylim(0.3 / (nmin or 1), 2)
        ins.set_xlim(RAY_INSET_X0, xr)
        ins.set_ylim(0.3 / (nmin or 1), 2 * np.exp(-RAY_INSET_X0 ** 2 / 2))
        ins.tick_params(labelsize=7)
        ins.set_title(f"tail close-up, x ≥ {RAY_INSET_X0:g}σ", fontsize=8, pad=2)
        r, f = row["raw"], row["filt"]
        lines = [("0.3", f"raw  σ {r['s']:.3f}  3σ {r['r3']:.2f}  5σ {r['r5']:.2f}"),
                 (col_f, f"filt σ {f['s']:.3f}  3σ {f['r3']:.2f}  5σ {f['r5']:.2f}")]
        for i, (c, txt) in enumerate(lines):
            ax.text(0.02, 0.03 + 0.09 * (len(lines) - 1 - i), txt, transform=ax.transAxes, va="bottom", ha="left",
                    family="monospace", fontsize=8.5, color=c,
                    bbox=dict(boxstyle="round,pad=0.15", fc="white", ec="none", alpha=0.85))
        bad = [f"{k}σ" for k in ("3", "5") if gaussianity.is_flag(f[f"r{k}"], f[f"p{k}"], ratio, p_max)]
        ax.set_title(f"{row['tone']}  —  " + (f"FLAG: filtered tail {', '.join(bad)}" if bad else "OK"),
                     fontsize=11, color="red" if bad else "black")
        ax.set_xlabel("x = amplitude / fitted σ", fontsize=10)
        ax.set_ylabel("P(X > x)", fontsize=10)
        ax.tick_params(labelsize=9)
        return png(fig)


def loud_png(t0: float, t1: float, tone: str) -> bytes | None:
    """Raw |z|, I, Q (units of sigma) around the loudest raw samples of `tone` in the period (cached)."""
    items = []
    for p in period.files_in_period(t0, t1):
        d = cache.load_ray(p, tone)
        if d is None or "loud_x" not in d:
            continue
        for k in range(len(d["loud_x"])):
            w = d["loud_wall"][k]
            if np.isfinite(w) and t0 <= w < t1:
                items.append((p, d, k))
    if not items:
        return None
    items.sort(key=lambda it: -it[1]["loud_x"][it[2]])
    items = items[:12]
    ncol = 2
    nrow = int(np.ceil(len(items) / ncol))
    with MPL:
        fig = Figure(figsize=(14, 0.8 + 2.9 * nrow), dpi=90, layout="constrained")
        axes = fig.subplots(nrow, ncol, squeeze=False)
        for ax in axes.flat[len(items):]:
            ax.set_visible(False)
        for ax, (p, d, k) in zip(axes.flat, items):
            dtt = d["loud_dt"]
            ax.plot(dtt, d["loud_i"][k], color="tab:blue", lw=0.6, alpha=0.7, label="I/σ")
            ax.plot(dtt, d["loud_q"][k], color="tab:orange", lw=0.6, alpha=0.7, label="Q/σ")
            ax.plot(dtt, d["loud_abs"][k], color="k", lw=1.0, label="|z|/σ")
            bl, fs, col = int(d["row_len"]), float(d["fs"]), int(d["loud_col"][k])
            for m in range(-5, 6):
                tb = (m * bl - col) / fs
                if dtt[0] <= tb <= dtt[-1]:
                    ax.axvline(tb, color="0.5", ls="--", lw=0.8)
            ax.set_xlim(dtt[0], dtt[-1])
            tag = "  ROW EDGE (artefact?)" if d["loud_edge"][k] else ""
            ax.set_title(f"{rome(d['loud_wall'][k]):%a %d %b %H:%M:%S}   |z|/σ = {d['loud_x'][k]:.2f}{tag}", fontsize=11)
            ax.set_xlabel("time from the loudest sample (s)", fontsize=10)
            ax.set_ylabel("units of σ", fontsize=10)
            ax.tick_params(labelsize=9)
            ax.grid(alpha=0.5, linestyle="dashed")
        axes.flat[0].legend(fontsize=9, loc="upper right", ncol=3)
        fig.suptitle(f"{tone}: the {len(items)} loudest groups of raw samples in the period, sorted by |z|/σ; "
                     f"dashed grey = row boundaries", fontsize=12)
        return png(fig)


# ================================================================ Filtered (OF)
def run_of(job, t0: float, t1: float, config=None) -> dict:
    """Every OF event (> of.EVENT_SNR, cached or computed) of every tone and file of the period."""
    files = sorted(period.files_in_period(t0, t1), key=cache.date_key)
    tones = order_tones(period.period_tones(files))
    job.progress(0, len(tones), "")
    events = []
    for k, t in enumerate(tones):
        for p in files:
            d = period._of(p, t, lambda m: job.progress(None, None, m), config)
            if d is None:
                continue
            for j in range(len(d["ev_snr"])):
                w = float(d["ev_wall"][j])
                if t0 <= w < t1:
                    events.append({"tone": t, "file": p.name, "snr": float(d["ev_snr"][j]), "wall": w,
                                   "edge": bool(d["ev_edge"][j]), "dt": d["snip_dt"], "y": d["snip_y"][j],
                                   "z": d["snip_z"][j]})
        job.progress(k + 1, None, f"optimum filter {t}")
    return {"t0": t0, "t1": t1, "files": [p.name for p in files], "tones": tones, "events": events,
            "cfg": None if config is None else config.path.name.split("_", 1)[-1]}


def of_json(res) -> dict:
    return {"t0": res["t0"], "t1": res["t1"], "files": res["files"], "cfg": res["cfg"], "n": len(res["events"])}


def _family(t):
    q = tonenames.parse_tone(t)
    return (q["harmonic"] or 99, q["polarisation"] or "", q["suffix"] or "")


def of_select(res, crystal: str, thr0: float, nmax: int, how: str) -> dict:
    """Events shown: crystal ('all' for every crystal), above thr0, at most nmax (threshold raised), sorted."""
    thr0 = max(thr0, aof.EVENT_SNR)
    ev = [(i, e) for i, e in enumerate(res["events"])
          if (crystal == "all" or group_of(e["tone"]) == crystal) and e["snr"] > thr0]
    thr = thr0
    if len(ev) > nmax:                  # raise the threshold so that at most nmax panels are shown
        thr = sorted((e["snr"] for _, e in ev), reverse=True)[nmax]
        ev = [(i, e) for i, e in ev if e["snr"] > thr]
    order = {t: i for i, t in enumerate(res["tones"])}
    keys = {"absolute time": lambda ie: ie[1]["wall"],
            "SNR": lambda ie: -ie[1]["snr"],
            "tone": lambda ie: (order.get(ie[1]["tone"], 999), ie[1]["wall"]),
            "mode family": lambda ie: (_family(ie[1]["tone"]), GROUPS.index(group_of(ie[1]["tone"])), ie[1]["wall"]),
            "crystal": lambda ie: (GROUPS.index(group_of(ie[1]["tone"])), ie[1]["wall"])}
    ev.sort(key=keys.get(how, keys["absolute time"]))
    return {"thr": thr, "thr0": thr0, "raised": thr > thr0,
            "events": [{"i": i, "tone": e["tone"], "snr": round(e["snr"], 2), "wall": e["wall"], "edge": e["edge"],
                        "when": f"{rome(e['wall']):%d %b %H:%M:%S}", "file": e["file"],
                        "loud": e["snr"] > aof.LOUD_SNR} for i, e in ev]}


def of_event_png(res, i: int, thr: float) -> bytes:
    e = res["events"][i]
    with MPL:
        fig = Figure(figsize=(5.6, 3.6), dpi=100, layout="constrained")
        ax = fig.add_subplot()
        c = group_color(e["tone"])
        ax.plot(e["dt"], e["z"], color="0.55", lw=0.7, label="|z|/σ raw (unfiltered)")
        ax.plot(e["dt"], e["y"], color=c, lw=1.4, label="|y| filtered (SNR)")
        ax.axhline(thr, color="r", ls=":", lw=1, label=f"threshold {thr:.2f}")
        ax.axvline(0, color="k", lw=0.5)
        ax.set_xlim(e["dt"][0], e["dt"][-1])
        ax.set_xlabel("time from filter peak (s)", fontsize=10)
        ax.set_ylabel("SNR  /  |z|/σ", fontsize=10)
        ax.tick_params(labelsize=9)
        ax.grid(alpha=0.5, linestyle="dashed")
        tag = "  ROW-EDGE ARTEFACT" if e["edge"] else ("  LOUD" if e["snr"] > aof.LOUD_SNR else "")
        ax.set_title(f"{e['tone']}   {rome(e['wall']):%d %b %H:%M:%S}   SNR {e['snr']:.1f}{tag}", fontsize=10.5,
                     color="red" if tag else "black")
        ax.legend(fontsize=7.5, loc="upper right")
        return png(fig)
