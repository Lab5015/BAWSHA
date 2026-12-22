"""Data-quality tabs other than the Overview, on the days shown: PSD, Fit results, Coverage & timing,
RMS, Spectrogram. Each tab is a job (webapp.jobs: computed once, shared, with progress and Stop) and
PNGs drawn from its result with the display options of the page (crystal, zoom, units, thresholds),
which need no new computation.

From the cache when possible (1-block Welch, 10-min slices); otherwise from the raw files (slow).

  PSD          one panel per tone: Welch PSD of the whole selection or of time chunks, Lorentzian fit
  Fit results  table of fc, Gamma, height, background, Q per tone and chunk; their evolution vs time
  Coverage     timing checks per file (missing blocks, duplicates, ...), coverage timeline per file and tone
  RMS          per-block RMS vs time with steps and spikes (analysis.rms)
  Spectrogram  slices of N blocks around the line, Lorentz centre per slice

Ported from the GUI (repo sloppate, gui/src/monitor_gui.py, commit 391a55c).
"""
from __future__ import annotations

import matplotlib
import matplotlib.dates as mdates
import numpy as np
from matplotlib.figure import Figure
from scipy import ndimage

from analysis import linefit, psd as apsd, rms as arms
from bawmon import cache, period, squidcal

from . import timeaxis
from .common import (FIT_FMAX, FIT_FMIN, MPL, ROME, fmt_date_axis, group_of, order_tones, png, rome,
                     short_files, stamp)
from .overview import day_ranges

GW_BLOCK_S = 2560 / 262.144         # one block, s


def files_key(files) -> tuple:
    return tuple(stamp(p) for p in files)


def tones_of(files) -> list[str]:
    return order_tones(period.period_tones(files))


def _cached(files, tone):
    feats = [cache.load_tone(p, tone) for p in files]
    return None if any(f is None for f in feats) else feats


def vphi_of(tone, x, override: dict) -> float | None:
    c = group_of(tone)
    if c in override:
        return override[c]
    if x is None or not np.isfinite(x.get("t_first", np.nan)):
        return None
    return squidcal.vphi(c, 0.5 * (x["t_first"] + x["t_last"])) if c != "other" else None


# ---------------------------------------------------------------- time span of the days, chunks
def span(files) -> tuple[float, float]:
    """First block to end of the last block of the days (cached features, else read from the files)."""
    got = {p.name: (a, b) for p, a, b in day_ranges(files)}
    rs = [got.get(p.name) or apsd.file_time_range(p) for p in files]
    return min(r[0] for r in rs), max(r[1] for r in rs)


def windows(files, mode: str, hours: float, idx: int, overlay: bool):
    if mode != "chunks" or not files:
        return [(-np.inf, np.inf)], ["all"]
    t0, t1 = span(files)
    edges = apsd.chunk_edges(t0, t1, hours)
    labels = [f"{rome(a):%d %b %H:%M}–{rome(b):%H:%M}" for a, b in edges]
    if overlay:
        return edges, labels
    k = min(max(idx, 0), len(edges) - 1)
    return [edges[k]], [labels[k]]


def span_info(files, hours: float) -> dict:
    t0, t1 = span(files)
    edges = apsd.chunk_edges(t0, t1, hours)
    return {"t0": t0, "t1": t1, "from": f"{rome(t0):%d %b %H:%M}", "to": f"{rome(t1):%d %b %H:%M}",
            "hours": (t1 - t0) / 3600, "n_chunks": len(edges),
            "labels": [f"{rome(a):%d %b %H:%M}–{rome(b):%H:%M}" for a, b in edges]}


# ================================================================ PSD + fits
def _fit_all(psd: dict, fit_hz: float) -> dict:
    fits = {}
    for tone, res in psd.items():
        fits[tone] = []
        for x in res:
            fit = None
            if x is not None:
                try:
                    fit = linefit.fit_peak(x["f"], x["psd"], x["LO_frequency"], span=fit_hz, fmin=FIT_FMIN,
                                           fmax=FIT_FMAX)
                except Exception:
                    fit = None
            fits[tone].append(fit)
    return fits


def run_psd(job, files, wins, labels, nblocks: int, do_fit: bool, fit_hz: float) -> dict:
    tones = tones_of(files)
    job.progress(0, len(tones), "")
    out = {}
    for k, t in enumerate(tones):
        cached = _cached(files, t) if nblocks == 1 else None
        if cached is not None:
            out[t] = apsd.combine_slices(cached, wins)
        else:
            out[t] = apsd.psd_windows(files, t, wins, nblocks, lambda m: job.progress(None, None, m))
        job.progress(k + 1, None, f"{t}: {'from cache' if cached is not None else 'read'}")
    fits = _fit_all(out, fit_hz) if do_fit else {}
    return {"files": [p.name for p in files], "tones": tones, "windows": wins, "labels": labels,
            "nblocks": nblocks, "psd": out, "fits": fits}


def psd_json(res) -> dict:
    by = {}
    for t in res["tones"]:
        if any(x is not None for x in res["psd"][t]):
            by.setdefault(group_of(t), []).append(t)
    return {"files": res["files"], "labels": res["labels"], "nblocks": res["nblocks"], "tones": by,
            "fitted": bool(res["fits"])}


def psd_png(res, tone, zoom: bool, zoom_hz: float, logy: bool, flux: bool, override: dict) -> bytes:
    rs = res["psd"][tone]
    fits = res["fits"].get(tone, [None] * len(rs))
    nwin = len(res["windows"])
    first = next(x for x in rs if x is not None)
    f_peak = linefit.peak_over_floor(first["f"], first["psd"], FIT_FMIN, FIT_FMAX)["f"]
    with MPL:
        fig = Figure(figsize=(5.6, 4.4), dpi=100, layout="constrained")
        ax = fig.add_subplot()
        cmap = matplotlib.colormaps["viridis"]
        lines, vphi_ref = [], None
        for k, (x, lab, fit) in enumerate(zip(rs, res["labels"], fits)):
            if x is None:
                continue
            v = vphi_of(tone, x, override)
            vphi_ref = vphi_ref or v
            unit = (lambda p: squidcal.flux_asd(p, v)) if flux and v else (lambda p: p)
            color = "b" if nwin == 1 else cmap(k / max(nwin - 1, 1))
            sel = np.abs(x["f"] - f_peak) <= zoom_hz if zoom else slice(None)
            ax.plot(x["f"][sel], unit(x["psd"][sel]), "." if zoom else "-", color=color, ms=3, lw=0.6,
                    label=f"{lab} ({x['n_blocks']} blocks)")
            if fit is not None:
                fs = np.abs(fit["f_fine"] - f_peak) <= zoom_hz if zoom else slice(None)
                ax.plot(fit["f_fine"][fs], unit(fit["psd_fit"][fs]), "-", color="r" if nwin == 1 else color, lw=1.2)
                pre = "" if nwin == 1 else f"#{k} "
                if flux and v:
                    second = (f"A = {squidcal.flux_from_v_asd(fit['A'][0], v):.2f}  "
                              f"bg = {squidcal.flux_from_v_asd(fit['bg'][0], v):.2f} µΦ0/√Hz  Q = {fit['Q'][0]:.1e}")
                else:
                    second = f"A² = {fit['A'][0]**2:.2e} V²/Hz   Q = {fit['Q'][0]:.2e}"
                lines.append(f"{pre}Γ = {fit['Gamma'][0]:.3f} ± {fit['Gamma'][1]:.0e} Hz\n{' ' * len(pre)}{second}")
        if lines:
            txt = "\n".join(lines[:4]) + ("\n…" if len(lines) > 4 else "")
            ax.text(0.02, 0.98, txt, transform=ax.transAxes, va="top", ha="left", family="monospace",
                    fontsize=7.5 if nwin > 1 else 8.5,
                    bbox=dict(boxstyle="round,pad=0.2", fc="white", alpha=0.85)).set_in_layout(False)
        ax.set_title(f"{tone}   ($f_0$ = {first['LO_frequency']:.0f} Hz)", fontsize=11)
        ax.set_xlabel("frequency above LO (Hz)", fontsize=10)
        if flux and vphi_ref:
            ax.set_ylabel(r"flux ASD ($\mu\Phi_0/\sqrt{Hz}$)", fontsize=10)
        else:
            ax.set_ylabel(r"PSD ($V^2$/Hz)" + ("  [no V_Φ]" if flux else ""), fontsize=10)
        ax.tick_params(labelsize=9)
        ax.yaxis.get_offset_text().set_fontsize(9)
        if logy:
            ax.set_yscale("log")
        elif lines:                         # room above the peak for the text box
            lo, hi = ax.get_ylim()
            ax.set_ylim(lo, hi + (0.3 + 0.12 * min(len(lines), 4)) * (hi - lo))
        ax.grid(which="both", alpha=0.7, linestyle="dashed")
        if nwin > 1:
            ax.legend(fontsize=7, loc="lower right", framealpha=0.85)
        return png(fig)


def fit_rows(res, crystal: str, override: dict) -> list[dict]:
    rows = []
    for tone in res["tones"]:
        if group_of(tone) != crystal or tone not in res["fits"]:
            continue
        for lab, fit, x in zip(res["labels"], res["fits"][tone], res["psd"][tone]):
            if fit is None:
                continue
            v = vphi_of(tone, x, override)
            rows.append({"tone": tone, "window": lab, "fc": fit["fc"][0], "Gamma": fit["Gamma"][0],
                         "dGamma": fit["Gamma"][1], "A2": fit["A"][0] ** 2, "bg2": fit["bg"][0] ** 2,
                         "bg_flux": None if not v else float(squidcal.flux_from_v_asd(fit["bg"][0], v)),
                         "vphi": v, "Q": fit["Q"][0], "dQ": fit["Q"][1], "chi2": fit["chi2_ndof"],
                         "valid": bool(fit["valid"]),
                         "bad": (not fit["valid"]) or fit["chi2_ndof"] > 3})
    return rows


def fitparams_png(res, crystal: str) -> bytes:
    """Gamma, A^2, Q of every tone of the crystal: side by side (one span) or vs chunk time."""
    fits = {t: fl for t, fl in res["fits"].items() if group_of(t) == crystal}
    names = (("Gamma", "Γ HWHM (Hz)"), ("A", "height A² (V²/Hz)"), ("Q", "Q"))
    nwin = len(res["windows"])
    with MPL:
        fig = Figure(figsize=(14, 8.5), dpi=90, layout="constrained")
        axes = fig.subplots(3, 1, sharex=True)
        if nwin == 1:
            tl = list(fits)
            for i, (key, lab) in enumerate(names):
                ax = axes[i]
                for k, t in enumerate(tl):
                    fit = fits[t][0]
                    if fit is None:
                        continue
                    v, e = fit[key]
                    if key == "A":
                        v, e = v ** 2, 2 * v * e
                    ok = fit["valid"] and fit["chi2_ndof"] <= 3
                    ax.errorbar(k, v, yerr=e, marker="o", ms=4, capsize=2, color="tab:blue" if ok else "tab:red")
                ax.set_yscale("log")
                ax.grid(alpha=0.6, linestyle="dashed", which="both")
                ax.set_ylabel(lab)
            axes[0].set_title(crystal)
            axes[-1].set_xticks(range(len(tl)), tl, rotation=45, ha="right", fontsize=10)
            fig.suptitle("Lorentzian fit of the whole span, every tone (red = invalid or χ²/ndof > 3);  "
                         "choose 'Chunks' + 'overlay all chunks' in the PSD tab for the time evolution", fontsize=11)
            return png(fig)
        tmid = np.array([0.5 * (a + b) for a, b in res["windows"]])
        have = [k for k in range(nwin) if any(fl[k] is not None for fl in fits.values())]
        width = max(b - a for a, b in res["windows"])
        gax = timeaxis.GapAxis.from_times(tmid[have], max_gap=max(timeaxis.MAX_GAP_S, 1.5 * width))
        for tone, fl in fits.items():
            idx = [k for k, x in enumerate(fl) if x is not None]
            if not idx:
                continue
            tt = gax.x(tmid[idx])
            axes[0].errorbar(tt, [fl[k]["Gamma"][0] for k in idx], yerr=[fl[k]["Gamma"][1] for k in idx],
                             marker="o", ms=3, capsize=2, label=tone)
            axes[1].errorbar(tt, [fl[k]["A"][0] ** 2 for k in idx],
                             yerr=[2 * fl[k]["A"][0] * fl[k]["A"][1] for k in idx], marker="o", ms=3, capsize=2)
            axes[2].errorbar(tt, [fl[k]["Q"][0] for k in idx], yerr=[fl[k]["Q"][1] for k in idx],
                             marker="o", ms=3, capsize=2)
        for i, (_, lab) in enumerate(names):
            axes[i].set_yscale("log")
            axes[i].grid(alpha=0.6, linestyle="dashed", which="both")
            gax.setup(axes[i], nticks=8, label=(i == 2))
            axes[i].set_ylabel(lab)
        axes[0].set_title(crystal)
        axes[0].legend(fontsize=9, ncol=4)
        axes[2].set_xlabel("chunk centre (Europe/Rome)" + ("" if not gax.gaps else ";  hatched = gap, not to scale"))
        fig.suptitle("Lorentzian fit parameters per chunk", fontsize=11)
        return png(fig)


# ================================================================ Coverage & timing
def run_coverage(job, files, tone_files) -> dict:
    job.progress(0, len(files), "")
    rows = []
    for k, p in enumerate(files):
        job.progress(k, None, f"timing: {p.name}")
        try:
            if cache.load_timing(p) is None:
                cache.save_timing(p)            # reads the block times of every tone once, then cached
            rows.append(cache.load_timing(p))
        except Exception as ex:
            rows.append({"file": p.name, "error": f"{type(ex).__name__}: {ex}"})
    per_tone = {}
    for t in tones_of(tone_files):              # block times of the days shown (cache only)
        feats = [d for d in (cache.load_tone(p, t) for p in tone_files) if d is not None]
        if feats:
            per_tone[t] = (np.sort(np.concatenate([d["t0"] for d in feats])), feats[0]["block_len"] / feats[0]["fs"])
    job.progress(len(files), None, "done")
    return {"rows": rows, "per_tone": per_tone}


def coverage_json(res) -> dict:
    good = sorted([r for r in res["rows"] if r and "error" not in r], key=lambda r: r["start"])
    out, prev = [], None
    for r in good:
        out.append({**{k: r[k] for k in ("file", "hours", "n_blocks", "missing_counter", "missing_t0", "partial",
                                         "duplicates", "backward", "tones_differ", "ok")},
                    "start": f"{rome(r['start']):%Y-%m-%d %H:%M:%S}", "stop": f"{rome(r['stop']):%Y-%m-%d %H:%M:%S}",
                    "gap_prev_min": None if prev is None else (r["start"] - prev) / 60})
        prev = r["stop"]
    errors = [r for r in res["rows"] if r and "error" in r]
    return {"rows": out, "errors": errors, "n_bad": sum(not r["ok"] for r in good) + len(errors)}


def coverage_png(res) -> bytes:
    good = sorted([r for r in res["rows"] if r and "error" not in r], key=lambda r: r["start"])
    per_tone = res["per_tone"]
    n_t = len(per_tone)
    h = (22 * (max(len(good), 2) + max(n_t, 2)) + 160) / 90
    with MPL:
        fig = Figure(figsize=(14, h), dpi=90, layout="constrained")
        if not good:
            fig.text(0.5, 0.5, "no file checked", ha="center", color="gray")
            return png(fig)
        if n_t:
            ax, ax2 = fig.subplots(2, 1, gridspec_kw={"height_ratios": [max(len(good), 2), max(n_t, 2)]})
        else:
            ax, ax2 = fig.add_subplot(111), None
        for i, r in enumerate(good):
            a, b = mdates.date2num(rome(r["start"])), mdates.date2num(rome(r["stop"]))
            ax.barh(i, b - a, left=a, height=0.6, color="tab:blue" if r["ok"] else "tab:red")
        ax.set_yticks(range(len(good)), [r["file"] for r in good], fontsize=9 if len(good) > 20 else 10)
        ax.invert_yaxis()
        ax.xaxis_date(tz=ROME)
        fmt_date_axis(ax)
        ax.set_xlabel("time (Europe/Rome)")
        ax.set_ylabel("file")
        ax.set_title("Coverage of each file (red = timing problem)")
        ax.grid(axis="x", alpha=0.7, linestyle="dashed")
        if ax2 is not None:
            n_gap_tones, day = 0, 86400.0
            for i, (t, (t0, T)) in enumerate(per_tone.items()):
                d = np.diff(t0)
                br = np.where(d > 1.5 * T)[0]
                starts = np.r_[t0[0], t0[br + 1]]
                stops = np.r_[t0[br] + T, t0[-1] + T]
                ax2.broken_barh([(mdates.date2num(rome(a)), (b - a) / day) for a, b in zip(starts, stops)],
                                (i - 0.3, 0.6), color="tab:blue")
                for a, b in zip(t0[br] + T, t0[br + 1]):       # gaps inside the data
                    ax2.broken_barh([(mdates.date2num(rome(a)), max((b - a) / day, 60 / day))], (i - 0.45, 0.9),
                                    color="tab:red")
                n_gap_tones += len(br) > 0
            ax2.set_yticks(range(n_t), list(per_tone), fontsize=9)
            ax2.set_ylim(n_t - 0.5, -0.5)
            ax2.xaxis_date(tz=ROME)
            fmt_date_axis(ax2)
            ax2.set_xlabel("time (Europe/Rome)")
            ax2.set_ylabel("tone")
            ax2.set_title(f"Blocks present per tone, days shown (red = gap > 1.5 block; "
                          f"{n_gap_tones} tone(s) with gaps)", fontsize=11)
            ax2.grid(axis="x", alpha=0.7, linestyle="dashed")
        return png(fig)


# ================================================================ RMS
def run_rms(job, files) -> dict:
    tones = tones_of(files)
    job.progress(0, len(tones), "")
    out = {}
    for k, t in enumerate(tones):
        cached = _cached(files, t)
        if cached is not None:
            out[t] = apsd.rms_slices(cached)
        else:
            out[t] = arms.rms_files(files, t, lambda m: job.progress(None, None, m))
        job.progress(k + 1, None, f"RMS {t}")
    return {"files": [p.name for p in files], "data": out}


def rms_json(res) -> dict:
    by = {}
    for t, d in res["data"].items():
        if d is not None:
            by.setdefault(group_of(t), []).append(t)
    return {"files": res["files"], "tones": by}


def rms_png(res, crystal: str, thr_pct: float, win: int) -> tuple[bytes, dict]:
    data = {t: d for t, d in res["data"].items() if d is not None and group_of(t) == crystal}
    thr, win = thr_pct / 100, int(win) | 1
    tl = list(data)
    ncol = 2 if len(tl) > 4 else 1
    nrow = max(int(np.ceil(len(tl) / ncol)), 1)
    info = {"events": 0, "bad": []}
    with MPL:
        fig = Figure(figsize=(14, 1.0 + 2.1 * nrow), dpi=90, layout="constrained")
        if not tl:
            fig.text(0.5, 0.5, f"no {crystal} tones", ha="center", color="gray")
            return png(fig), info
        axes = fig.subplots(nrow, ncol, squeeze=False, sharex=True)
        for ax in axes.flat:
            ax.set_visible(False)
        gax = timeaxis.GapAxis.from_times(*[data[t]["t0"] for t in tl])
        for i, tone in enumerate(tl):
            ax, d = axes[i // ncol, i % ncol], data[tone]
            ax.set_visible(True)
            o = np.argsort(d["t0"])
            t0, rms = np.asarray(d["t0"], float)[o], np.asarray(d["rms"], float)[o]
            med = np.median(rms)
            xx = gax.x(t0)
            ax.plot(*gax.with_breaks(t0, rms / med), lw=0.5, color="b", label="block RMS")
            run = np.exp(ndimage.median_filter(np.log(rms), size=win, mode="nearest"))
            ax.plot(*gax.with_breaks(t0, run / med), lw=1.2, color="k", label=f"running median ({win} blocks)")
            st = arms.detect_steps(rms, win, thr, 6.0)
            sp = arms.detect_spikes(rms, win, 8.0)
            for e in st["events"]:
                ax.axvline(xx[e["idx"]], color="r", ls="--", lw=1.2)
            if len(sp["idx"]):
                ax.plot(xx[sp["idx"]], rms[sp["idx"]] / med, "rx", ms=6)
            ne = len(st["events"]) + len(sp["idx"])
            info["events"] += ne
            if ne:
                info["bad"].append(tone)
            ax.set_ylabel("RMS / median", fontsize=10)
            ax.tick_params(labelsize=9)
            ax.set_title(f"{tone}: median {med:.2e} V, {len(st['events'])} step(s), {len(sp['idx'])} spike(s)",
                         fontsize=11, color="red" if ne else "black")
            ax.grid(alpha=0.7, linestyle="dashed")
            gax.setup(ax, nticks=8)
        for i in range(max(len(tl) - ncol, 0), len(tl)):     # lowest panel of each column
            axes[i // ncol, i % ncol].set_xlabel(
                "time (Europe/Rome)" + ("" if not gax.gaps else ";  hatched = gap, not to scale"), fontsize=10)
            axes[i // ncol, i % ncol].xaxis.set_tick_params(labelbottom=True)
        axes[0, 0].legend(fontsize=9, loc="upper right")
        fig.suptitle(f"{crystal}: block RMS / median;  red dashed = step > {100 * thr:.0f} %, x = spike;  "
                     f"{info['events']} event(s)", fontsize=12)
        return png(fig), info


# ================================================================ Spectrogram
def run_spec(job, files, tones, nsl: int, fmin: float, fmax: float) -> dict:
    job.progress(0, len(tones), "")
    out = {}
    for k, t in enumerate(tones):
        cached = _cached(files, t) if nsl % cache.SLICE_BLOCKS == 0 else None
        if cached is not None:
            r = apsd.spectrogram_slices(cached, nsl // cache.SLICE_BLOCKS, fmin, fmax)
        else:
            r = apsd.spectrogram_files(files, t, nsl, fmin, fmax, lambda m: job.progress(None, None, m))
        if r is not None and cached is not None and nsl == cache.SLICE_BLOCKS and len(r["t"]):
            # 10-min slices: the cached per-day centres, matched on the slice times
            cs = [cache.load_centres(p, t, d) for p, d in zip(files, cached)]
            tc = np.concatenate([c["t"] for c in cs])
            o = np.argsort(tc)
            tc = tc[o]
            j = np.clip(np.searchsorted(tc, r["t"]), 0, len(tc) - 1)
            hit = np.abs(tc[j] - r["t"]) < 1.0
            r["fc"] = np.where(hit, np.concatenate([c["fc"] for c in cs])[o][j], np.nan)
            r["dfc"] = np.where(hit, np.concatenate([c["dfc"] for c in cs])[o][j], np.nan)
        elif r is not None and r["S"].shape[1] > 0:          # other slice lengths: fit here
            f0 = linefit.peak_over_floor(r["f"], r["S"].mean(axis=1), FIT_FMIN, FIT_FMAX)["f"]
            r["fc"], r["dfc"] = apsd.slice_centres(r["f"], r["S"], 0.0, f0)
        out[t] = r
        job.progress(k + 1, None, f"spectrogram {t}: {'from cache' if cached is not None else 'read'}")
    return {"files": [p.name for p in files], "tones": tones, "res": out, "nsl": nsl}


def spec_json(res) -> dict:
    by = {}
    for t in res["tones"]:
        if res["res"].get(t) is not None:
            by.setdefault(group_of(t), []).append(t)
    return {"files": res["files"], "tones": by, "nsl": res["nsl"], "one": len(res["tones"]) == 1}


def spec_png(res, tone, half: float | None, rel: bool, centre: bool) -> bytes:
    r = res["res"][tone]
    one = len(res["tones"]) == 1
    S, fr = r["S"], r["f"]
    if half is not None:                # band centred on the peak of the time-averaged spectrum
        f0 = linefit.peak_over_floor(fr, S.mean(axis=1), FIT_FMIN, FIT_FMAX)["f"]
        band = np.abs(fr - f0) <= half
        if band.sum() >= 2:
            S, fr = S[band], fr[band]
    if rel:
        Z = 10 * np.log10(S / np.median(S, axis=0, keepdims=True))
        kw = dict(vmin=0, vmax=np.percentile(Z, 99.9))
    else:
        Z = np.log10(S)
        kw = dict(vmin=np.percentile(Z, 1), vmax=np.percentile(Z, 99.9))
    o = np.argsort(r["t"])
    tt, Z = np.asarray(r["t"], float)[o], Z[:, o]
    with MPL:
        fig = Figure(figsize=(14, 6) if one else (5.6, 4.2), dpi=100 if not one else 90, layout="constrained")
        ax = fig.add_subplot()
        gax = timeaxis.GapAxis.from_times(tt, max_gap=max(timeaxis.MAX_GAP_S, 3 * r["slice_blocks"] * GW_BLOCK_S))
        for sl in gax.runs(tt):
            im = ax.pcolormesh(gax.x(tt[sl]), fr, Z[:, sl], shading="nearest", cmap="magma", rasterized=True, **kw)
        has_c = centre and "fc" in r
        if has_c:
            ax.errorbar(*gax.with_breaks(tt, r["fc"][o]), yerr=None, fmt="-", color="red", lw=0.9, zorder=4)
            ax.errorbar(gax.x(tt), r["fc"][o], yerr=r["dfc"][o], fmt="none", ecolor="red", elinewidth=0.7,
                        capsize=0, zorder=4, label="Lorentz centre ± error (per slice)")
            if one:
                ax.legend(loc="upper right", fontsize=10)
        df = (fr[1] - fr[0]) / 2 if len(fr) > 1 else 0.05
        ax.set_ylim(fr[0] - df, fr[-1] + df)
        fs = 11 if one else 9
        gax.setup(ax, nticks=10 if one else 4, fontsize=fs)
        ax.set_xlabel("time (Europe/Rome)" + ("" if not gax.gaps else ";  hatched = gap, not to scale"), fontsize=fs)
        ax.set_ylabel("f above LO (Hz)", fontsize=fs)
        ax.tick_params(labelsize=fs - 1)
        ttl = tone
        if has_c:
            ttl += f"   (centre in {np.isfinite(r['fc']).sum()}/{len(r['fc'])} slices)"
        T = r["slice_blocks"] * GW_BLOCK_S
        ax.set_title(ttl + (f"   —   slices of ~{T / 60:.0f} min, {short_files(res['files'])}" if one else ""),
                     fontsize=fs + 1)
        cb = fig.colorbar(im, ax=ax, pad=0.01)
        cb.set_label("PSD / median (dB)" if rel else r"log$_{10}$ PSD ($V^2$/Hz)", fontsize=fs)
        cb.ax.tick_params(labelsize=fs - 1)
        return png(fig)
