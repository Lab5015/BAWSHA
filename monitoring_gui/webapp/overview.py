"""Overview (Data quality): every tone of a crystal over the days shown, one colour per day.

One PNG per tone, three panels as in the GUI:
  top     PSD (V^2/Hz) or flux ASD (uPhi0/sqrt(Hz), through the SQUID V_Phi) of each day around
          the line, with the Lorentzian fit; Gamma and background (in flux units) written per day;
  middle  block RMS / median vs time, one colour per day;
  bottom  spectrogram of the 10-min slices around the line, with the Lorentz centre +- error of
          every slice (red).
Time axes compress gaps longer than 3 h (timeaxis.GapAxis). The title turns red, with the count,
when the RMS of the days shown has steps or spikes (analysis.rms).
Only the shared cache is read (bawmon.cache, filled by the daemon): a tone not cached yet is
drawn as "not cached yet".

Ported from the GUI (repo sloppate, gui/src/monitor_gui.py: load_overview, redraw_overview,
commit 391a55c).
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import numpy as np
from matplotlib.figure import Figure

from analysis import linefit, psd as apsd, rms as arms, tones as tonenames
from bawmon import cache, squidcal

from . import timeaxis
from .common import DAY_COLORS, FIT_FMAX, FIT_FMIN, GROUPS, MPL, ROME, group_of, png, stamp
from .jobs import Memo

FIGSIZE, DPI = (5.6, 5.4), 100

_DAYS = Memo(160)                   # (file stamp, tone) -> cached features + day PSD, fit, slice centres
_PNG = Memo(400)                    # (inputs, file stamps) -> PNG bytes


def day_start(path: Path) -> float:
    return cache.date_key(path).replace(tzinfo=ROME).timestamp()


# ---------------------------------------------------------------- data
def day_entry(path: Path, tone: str) -> dict | None:
    """Cached features of (file, tone) with the PSD of the whole file, its Lorentzian fit and the
    centres of the 10-min slices; None if not cached yet."""
    def make():
        feats = cache.load_tone(path, tone)
        if feats is None:
            return None
        p = apsd.combine_slices([feats], [(-np.inf, np.inf)])[0]
        try:
            fit = linefit.fit_peak(p["f"], p["psd"], p["LO_frequency"], span=5.0, fmin=FIT_FMIN, fmax=FIT_FMAX)
        except Exception:
            fit = None
        c = cache.load_centres(path, tone, feats)
        return {"file": path.name, "feats": feats, "psd": p, "fit": fit,
                "centres": None if c is None else (c["t"], c["fc"], c["dfc"])}
    return _DAYS.get((stamp(path), tone), make)


def rms_events(entries: list[dict]) -> dict | None:
    """Steps and spikes of the block RMS over the days shown (None if too few blocks)."""
    r = apsd.rms_slices([e["feats"] for e in entries])
    if r is None or len(r["rms"]) <= 100:
        return None
    st = arms.detect_steps(r["rms"], 31, 0.2, 6.0)
    sp = arms.detect_spikes(r["rms"], 31, 8.0)
    return {"steps": len(st["events"]), "spikes": len(sp["idx"])}


def vphi_default(crystal: str, t: float) -> float | None:
    return squidcal.vphi(crystal, t) if crystal in tonenames.CRYSTALS else None


def calibration_rows(files: list[Path]) -> dict:
    """Calibration row of each crystal at the end of the last day shown (defaults of the V_Phi panel)."""
    if not files:
        t = dt.datetime.now(ROME).timestamp()
    else:
        t = day_start(max(files, key=lambda p: (cache.date_key(p), p.name))) + 86400 - 60
    rows = squidcal.load_calibration()
    out = {}
    for c in tonenames.CRYSTALS:
        r = squidcal.calibration(c, t, rows)
        out[c] = None if r is None else {"squid": r["squid"], "channel": r["channel"], "V_phi": r["V_phi"],
                                         "valid_from": r["valid_from"]}
    return out


# ---------------------------------------------------------------- drawing
def _no_data(tone: str, text: str) -> bytes:
    with MPL:
        fig = Figure(figsize=FIGSIZE, dpi=DPI)
        ax = fig.add_subplot()
        ax.text(0.5, 0.5, f"{tone}\n{text}", ha="center", va="center", color="gray", fontsize=12,
                transform=ax.transAxes)
        ax.set_xticks([])
        ax.set_yticks([])
        return png(fig)


def tone_png(files: list[Path], tone: str, zoom: float = 4.0, flux: bool = False, centre: bool = True,
             vphi: float | None = None) -> bytes:
    """PNG of one tone over the days `files` (sorted by date). vphi: value typed by the user for
    the crystal of the tone (None: the calibration table at the middle of each day)."""
    key = (tuple(stamp(p) for p in files), tuple(cache.is_cached(p, tone) for p in files),   # redrawn once cached
           tone, round(zoom, 3), flux, centre, vphi)
    return _PNG.get(key, lambda: _draw(files, tone, zoom, flux, centre, vphi))


def _draw(files, tone, zoom, flux, centre, vphi_user) -> bytes:
    days = [day_entry(p, tone) for p in files]
    ref = next((d for d in reversed(days) if d is not None), None)
    if ref is None:
        return None if not files else _no_data(tone, "not cached yet")
    ev = rms_events([d for d in days if d is not None])
    crystal = group_of(tone)
    f0 = ref["fit"]["fc"][0] if ref["fit"] else linefit.peak_over_floor(
        ref["psd"]["f"], ref["psd"]["psd"], FIT_FMIN, FIT_FMAX)["f"]

    def vphi_of(d):
        if vphi_user:
            return vphi_user
        x = d["psd"]
        if not np.isfinite(x.get("t_first", np.nan)):
            return None
        return vphi_default(crystal, 0.5 * (x["t_first"] + x["t_last"]))

    def in_units(p, v):
        return squidcal.flux_asd(p, v) if flux and v else p

    with MPL:
        fig = Figure(figsize=FIGSIZE, dpi=DPI, layout="constrained")
        fig.get_layout_engine().set(h_pad=0.03, w_pad=0.03, hspace=0.02, wspace=0.02)
        gs = fig.add_gridspec(3, 1, height_ratios=[3, 1.1, 1.6])
        ax = fig.add_subplot(gs[0])
        ax_r = fig.add_subplot(gs[1])
        ax_s = fig.add_subplot(gs[2], sharex=ax_r)

        # --- PSD (or flux ASD) + fit: Gamma and background in flux units
        lines, vphi_ref = [], None
        for j, d in enumerate(days):
            if d is None:
                continue
            c = DAY_COLORS[j % len(DAY_COLORS)]
            v = vphi_of(d)
            vphi_ref = vphi_ref or v
            f, p = d["psd"]["f"], d["psd"]["psd"]
            sel = np.abs(f - f0) <= zoom
            ax.plot(f[sel], in_units(p[sel], v), ".", color=c, ms=2.5)
            fit = d["fit"]
            if fit is not None:
                fs = np.abs(fit["f_fine"] - f0) <= zoom
                ax.plot(fit["f_fine"][fs], in_units(fit["psd_fit"][fs], v), "-", color=c, lw=1.2)
                df = f[1] - f[0]
                warn = ("  (invalid)" if not fit["valid"] else "") + (
                    "  (< 1 bin: line)" if fit["Gamma"][0] < 0.5 * df else "")
                bg = "" if not v else f"  bg = {squidcal.flux_from_v_asd(fit['bg'][0], v):.2f} µΦ0/√Hz"
                lines.append((c, f"Γ = {fit['Gamma'][0]:.3f} Hz{bg}" + warn))
        for i, (c, txt) in enumerate(lines):
            ax.text(0.02, 0.97 - 0.13 * i, txt, transform=ax.transAxes, va="top", ha="left",
                    family="monospace", fontsize=9, color=c, clip_on=True,
                    bbox=dict(boxstyle="round,pad=0.15", fc="white", ec="none", alpha=0.8)).set_in_layout(False)
        bad = ev is not None and (ev["steps"] or ev["spikes"])
        flag = f"   —   RMS: {ev['steps']} step(s), {ev['spikes']} spike(s)" if bad else ""
        ax.set_title(f"{tone}   $f_0$ = {ref['psd']['LO_frequency'] / 1e6:.4f} MHz{flag}",
                     fontsize=10.5, color="red" if bad else "black")
        ax.set_xlabel("frequency above LO (Hz)", fontsize=9, labelpad=1)
        if flux and vphi_ref:
            ax.set_ylabel(r"flux ASD ($\mu\Phi_0/\sqrt{Hz}$)", fontsize=9)
        else:
            ax.set_ylabel(r"PSD ($V^2$/Hz)" + ("  [no V_Φ]" if flux else ""), fontsize=9)
        if lines:                           # room above the peak for the Gamma / bg lines
            lo, hi = ax.get_ylim()
            ax.set_ylim(lo, hi + (0.12 + 0.14 * len(lines)) * (hi - lo))
        ax.tick_params(labelsize=9, pad=1)
        ax.yaxis.get_offset_text().set_fontsize(9)
        ax.grid(alpha=0.6, linestyle="dashed")

        # --- block RMS / median vs time, one colour per day; gaps between days compressed
        names = [p.name for p in files]
        feats = [d["feats"] for d in days if d is not None]
        gax = timeaxis.GapAxis([(x["t0"][0], x["t0"][-1] + x["block_len"] / x["fs"]) for x in feats])
        med = float(np.median(np.concatenate([x["rms"] for x in feats])))
        for x in feats:
            j = names.index(x["file"])
            ax_r.plot(*gax.with_breaks(x["t0"], x["rms"] / med), lw=0.4, color=DAY_COLORS[j % len(DAY_COLORS)])
        lo, hi = np.percentile(np.concatenate([x["rms"] for x in feats]) / med, [0.1, 99.9])
        pad = max(0.02, 0.15 * (hi - lo))
        ax_r.set_ylim(lo - pad, hi + pad)
        ax_r.set_ylabel("RMS/med", fontsize=9)
        ax_r.grid(alpha=0.6, linestyle="dashed")

        # --- spectrogram of the 10-min slices around the peak (+ Lorentz centre per slice)
        mesh = []
        for x in feats:
            band = np.abs(x["f"] - f0) <= zoom
            tm = 0.5 * (x["slice_t0"] + x["slice_t1"])
            o = np.argsort(tm)
            mesh.append((tm[o], x["f"][band], np.log10(np.asarray(x["S"], float)[o][:, band].T)))
        if mesh and all(m[1].shape == mesh[0][1].shape for m in mesh):
            allz = np.concatenate([m[2].ravel() for m in mesh])
            vmin, vmax = np.percentile(allz, 1), np.percentile(allz, 99.9)
            for tm, fb, Z in mesh:
                for sl in gax.runs(tm):
                    ax_s.pcolormesh(gax.x(tm[sl]), fb, Z[:, sl], shading="nearest", cmap="magma",
                                    rasterized=True, vmin=vmin, vmax=vmax)
            ax_s.set_ylim(mesh[0][1][0], mesh[0][1][-1])
            if centre:
                for d in days:
                    if d is None or d["centres"] is None:
                        continue
                    tm, fc, dfc = d["centres"]
                    ax_s.errorbar(gax.x(tm), fc, yerr=dfc, fmt="-", color="red", lw=0.7,
                                  elinewidth=0.5, capsize=0, alpha=0.85, zorder=4)
        gax.setup(ax_s, nticks=4, fontsize=9)
        gax.setup(ax_r, nticks=4, label=False)
        ax_r.tick_params(labelsize=9, pad=1, labelbottom=False)
        ax_s.set_ylabel("f (Hz)", fontsize=9)
        ax_s.set_xlabel("time (Rome)" + ("" if not gax.gaps else ", gaps not to scale"), fontsize=9, labelpad=1)
        ax_s.tick_params(labelsize=9, pad=1)
        return png(fig)


def day_ranges(files: list[Path]) -> list[tuple[Path, float, float]]:
    """(file, first block time, end of last block) of every day with cached features (banner, cryostat)."""
    out = []
    for p in files:
        for t in ("tb_3C", "rk27_3A", "rk08_3A", *cache.monitored_tones(p)):
            if not cache.is_cached(p, t):
                continue
            e = day_entry(p, t)
            if e is not None and len(e["feats"]["t0"]):
                f = e["feats"]
                out.append((p, float(f["t0"][0]), float(f["t0"][-1]) + f["block_len"] / f["fs"]))
                break
    return out


# ---------------------------------------------------------------- page data
def page(files: list[Path]) -> dict:
    """What the page needs besides the PNGs: the days (timing check), the tones of each crystal with
    their cache state, the V_Phi defaults."""
    tones = cache.monitored_tones(files[-1]) if files else []
    by_group = {g: [] for g in GROUPS}
    n_missing = 0
    for t in tones:
        cached = [cache.is_cached(p, t) for p in files]
        n_missing += cached.count(False)
        by_group[group_of(t)].append({"tone": t, "cached": cached})
    days = []
    for j, p in enumerate(files):
        tim = cache.load_timing(p)
        days.append({"name": p.name, "date": f"{cache.date_key(p):%a %d %b %Y}",
                     "color": DAY_COLORS[j % len(DAY_COLORS)],
                     "timing": None if tim is None else {"ok": bool(tim["ok"]), "hours": float(tim["hours"])}})
    return {"days": days, "tones": by_group, "missing": n_missing, "vphi": calibration_rows(files)}
