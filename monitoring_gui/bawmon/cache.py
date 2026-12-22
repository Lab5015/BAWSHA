"""Shared cache of the BAW monitor: per (closed .gw file, tone) results of the `analysis` library.

One read of a tone (GwReader get_reso_data + get_IQ) produces:
  <tone>.npz         psd.slice_features: 10-min slice PSDs, per-block RMS (spectra, spectrogram, RMS)
  <tone>.ray.npz     gaussianity.rayleigh_features of the raw z (tau from the day's fit)
  <tone>.of.npz      of.of_features: optimum-filter statistics and events (parameters: modes.of_params)
  <tone>.centre.npz  Lorentz centre of every slice (psd.slice_centres_of, from <tone>.npz)
Per file:
  timing.json        timing.file_summary
  coinc.npz          all tones around every OF trigger (coinc), once every tone has its OF entry
  fit_summary.csv    whole-day Lorentzian fit of every tone, background in uPhi0/sqrt(Hz) (squidcal)
Each product has its own version, so one can be added or changed without recomputing the others.
An entry is stale if the size or mtime of the source file, or the version, changed.

Location: settings.CACHE_DIR/<file stem>_gw/ . There is one cache for all users and processes
(daemon, web server), so every write is safe against concurrent writers:
  - a file is written under a unique temporary name in the same folder (tempfile.mkstemp) and
    renamed onto the final name (os.replace, atomic): a reader sees the old file or the new one,
    never half a file, and two writers never write into the same temporary file;
  - the computation of an entry runs under a lock (fcntl.flock on .<tone>.lock): a second process
    that needs the same entry waits, then finds it fresh and does not compute it again.
The cache is regenerable. Its size is limited (settings.CACHE_MAX_GB): beyond it prune_cache removes
whole day folders, the ones written longest ago first, never the days the daemon keeps (the only
automatic deletion).
"""
from __future__ import annotations

import contextlib
import csv
import datetime as dt
import fcntl
import io
import json
import os
import shutil
import tempfile
import time
from pathlib import Path

import numpy as np

from analysis import coinc, gaussianity, modes, of, psd, timing, tones as tonenames
from rw import gw_handler

from . import settings, squidcal

SLICE_BLOCKS = psd.SLICE_BLOCKS
VERSION = 1
RAY_VERSION = 4                 # 2: loudest groups; 3: 10-min slice tail counts; 4: + slice histograms
OF_VERSION = 2                  # 2: 10-min block histograms of |y|
CENTRE_VERSION = 1              # Lorentz centre of every 10-min slice (spectrogram overlay)
COINC_VERSION = 1
TMP_MAX_AGE_S = 3600            # temporary files older than this are leftovers of a killed writer

# cached results combined over files and time windows (the library functions, re-exported)
psd_from_cache = psd.combine_slices
spectrogram_from_cache = psd.spectrogram_slices
rms_from_cache = psd.rms_slices


# ---------------------------------------------------------------- files and tones
def cache_dir() -> Path:
    """settings.CACHE_DIR, refused if it lies inside the data folder (the cache deletes old days)."""
    c = Path(settings.CACHE_DIR).resolve()
    data = Path(settings.GW_DIR).resolve().parent
    if c == data or data in c.parents:
        raise RuntimeError(f"cache folder {c} is inside the data folder {data}: refusing to use it")
    return c


def date_key(path) -> dt.datetime:
    try:
        return dt.datetime.strptime(Path(path).name[:6], "%d%m%y")
    except ValueError:
        return dt.datetime.min


def closed_gw_files(directory=None) -> list[Path]:
    """All *.gw files that are closed (rw.gw_handler.is_closed), sorted by name."""
    directory = Path(settings.GW_DIR if directory is None else directory)
    out = []
    for p in sorted(directory.glob("*.gw")):
        try:
            if gw_handler.is_closed(p):
                out.append(p)
        except FileNotFoundError:           # removed between glob and stat
            pass
    return out


def open_reader(path):
    """GwReader of a closed file (PermissionError for today's file or one still being written)."""
    return gw_handler.open_closed(path)


def monitored_files(n_days: int = 2) -> list[Path]:
    """The n most recent closed files by the date in their name (no *_repacked copies)."""
    files = [p for p in closed_gw_files() if "repacked" not in p.name]
    files.sort(key=lambda p: (date_key(p), p.name))
    return files[-n_days:]


def monitored_tones(path) -> list[str]:
    """All tones of a file except the 'nada' references."""
    return [t for t in open_reader(path).get_tones_labels() if not tonenames.is_reference(t)]


_TABLE: dict = {}


def mode_table() -> list[dict]:
    """Mode table of the run (settings.MODE_TABLE), reloaded when the file changes; [] if missing."""
    p = Path(settings.MODE_TABLE)
    try:
        key = (str(p), p.stat().st_mtime)
    except FileNotFoundError:
        return []
    if _TABLE.get("key") != key:
        _TABLE.update(key=key, rows=modes.load_table(p))
    return _TABLE["rows"]


# ---------------------------------------------------------------- safe writes and locks
def file_stamp(path, version: int = VERSION) -> dict:
    st = Path(path).stat()
    return {"size": st.st_size, "mtime": st.st_mtime, "version": version}


def _dir(path) -> Path:
    return cache_dir() / Path(path).name.replace(".", "_")


def atomic_write(target: Path, write) -> None:
    """Write `target` through write(fh) on a unique temporary file in the same folder, then rename it.

    The temporary name is unique per call (mkstemp), so concurrent writers of the same target never
    share a file; the last rename wins and readers always see a complete file. On error the
    temporary file is removed and the old target is left as it was.
    """
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            write(fh)
        os.chmod(tmp, 0o644)                    # mkstemp creates 0600
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def save_npz(target: Path, stamp, arrays: dict) -> None:
    """np.savez of `arrays` plus the stamp (dict -> JSON, or a ready JSON string), atomically."""
    s = stamp if isinstance(stamp, str) else json.dumps(stamp)
    atomic_write(target, lambda fh: np.savez(fh, stamp=s, **arrays))


def save_text(target: Path, text: str) -> None:
    atomic_write(target, lambda fh: fh.write(text.encode()))


@contextlib.contextmanager
def entry_lock(path, name: str):
    """Exclusive lock on the cache entry `name` of file `path`, across processes and threads.

    flock locks belong to the open file, so two threads of one process exclude each other too.
    Lock files (empty) are left in place.
    """
    d = _dir(path)
    d.mkdir(parents=True, exist_ok=True)
    with open(d / f".{name}.lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _fresh(npz: Path, path, version: int) -> bool:
    if not npz.exists():
        return False
    try:
        with np.load(npz) as d:
            return json.loads(str(d["stamp"])) == file_stamp(path, version)
    except Exception:
        return False


def _load(npz: Path) -> dict:
    with np.load(npz) as d:
        return {k: d[k] for k in d.files if k != "stamp"}


# ---------------------------------------------------------------- per-tone entries
def tone_path(path, tone: str) -> Path:
    return _dir(path) / f"{tone}.npz"


def ray_path(path, tone: str) -> Path:
    return _dir(path) / f"{tone}.ray.npz"


def of_path(path, tone: str) -> Path:
    return _dir(path) / f"{tone}.of.npz"


def centre_path(path, tone: str) -> Path:
    return _dir(path) / f"{tone}.centre.npz"


def is_cached(path, tone: str) -> bool:
    return _fresh(tone_path(path, tone), path, VERSION)


def is_cached_ray(path, tone: str) -> bool:
    return _fresh(ray_path(path, tone), path, RAY_VERSION)


def is_cached_of(path, tone: str) -> bool:
    return _fresh(of_path(path, tone), path, OF_VERSION)


def is_cached_centre(path, tone: str) -> bool:
    return _fresh(centre_path(path, tone), path, CENTRE_VERSION)


def missing(path, tone: str) -> list[str]:
    """Products of (file, tone) not in the cache or stale, among feat, ray, of."""
    return [k for k, ok in (("feat", is_cached), ("ray", is_cached_ray), ("of", is_cached_of))
            if not ok(path, tone)]


def load_tone(path, tone: str) -> dict | None:
    """Cached psd.slice_features of (file, tone), with "file"; None if missing or stale."""
    if not is_cached(path, tone):
        return None
    try:
        out = _load(tone_path(path, tone))
    except (OSError, ValueError):            # replaced between the check and the read
        return None
    for k in ("fs", "LO_frequency"):
        out[k] = float(out[k])
    out["block_len"] = int(out["block_len"])
    out["file"] = Path(path).name
    return out


def load_ray(path, tone: str) -> dict | None:
    if not is_cached_ray(path, tone):
        return None
    try:
        out = _load(ray_path(path, tone))
    except (OSError, ValueError):
        return None
    for k in ("sigma", "sigma_I_over_Q", "corr_IQ", "pseudo_var", "tau", "t_start", "fs"):
        out[k] = float(out[k])
    for k in ("n", "overflow", "row_len"):
        out[k] = int(out[k])
    out["file"] = Path(path).name
    return out


def load_of(path, tone: str) -> dict | None:
    if not is_cached_of(path, tone):
        return None
    try:
        out = _load(of_path(path, tone))
    except (OSError, ValueError):
        return None
    for k in ("f_if", "tau", "B_Hz", "livetime_s", "mean_power", "expected_events4", "scale_max_dev",
              "day_minus_table_fwhm"):
        out[k] = float(out[k])
    for k in ("n_window", "n_events4", "n_loud"):
        out[k] = int(out[k])
    out["source"] = str(out["source"])
    out["file"] = Path(path).name
    return out


def save_tone(path, tone: str, feats: dict):
    save_npz(tone_path(path, tone), file_stamp(path), feats)


def save_ray(path, tone: str, ray: dict):
    save_npz(ray_path(path, tone), file_stamp(path, RAY_VERSION), ray)


def save_of(path, tone: str, res: dict):
    save_npz(of_path(path, tone), file_stamp(path, OF_VERSION), res)


def read_tone(reader, tone: str):
    """dic, z of one tone of a file (float32 I/Q, z in V with the DC removed)."""
    dic = reader.get_reso_data(tone, dtype=np.float32)[0]
    _, z = reader.get_IQ(dic)
    return dic, z


def compute_ray(dic, z, tau: float) -> dict:
    nb, bl = np.atleast_2d(dic["i"]).shape
    return gaussianity.rayleigh_features(z.reshape(nb, bl), np.asarray(dic["counter"]), float(dic["fs"]),
                                         float(dic["fir_dec"]), tau=tau, t0=np.atleast_1d(dic["t0"]))


def of_params(feats: dict | None, tone: str) -> dict | None:
    """Optimum-filter parameters (modes.of_params) with the mode table of settings.MODE_TABLE."""
    return modes.of_params(feats, tone, mode_table())


def compute_of(dic, z, params: dict) -> dict:
    nb, bl = np.atleast_2d(dic["i"]).shape
    out = of.of_features(z.reshape(nb, bl), np.asarray(dic["counter"]), float(dic["fs"]), float(dic["fir_dec"]),
                         params["f_if"], params["tau"], params["source"], t0=np.atleast_1d(dic["t0"]))
    out["day_minus_table_fwhm"] = params.get("day_minus_table_fwhm", np.nan)
    return out


def compute_missing(path, reader, tone: str, need=("feat", "ray", "of")) -> list[str]:
    """Compute and cache the requested products of (file, tone) with one read. Returns those computed.

    Runs under the entry lock; what another process cached in the meantime is not computed again.
    """
    with entry_lock(path, tone):
        need = [k for k in need if k in missing(path, tone)]
        if not need:
            return []
        rd = read_tone(reader, tone)
        feats = None
        if "feat" in need:
            feats = psd.slice_features(*rd)
            save_tone(path, tone, feats)
            feats = {**feats, "file": Path(path).name}
        else:
            feats = load_tone(path, tone)
        if "ray" in need:
            tau = modes.tau_from_day(feats) if feats is not None else 1.0
            save_ray(path, tone, compute_ray(*rd, tau))
        if "of" in need:
            params = of_params(feats, tone)
            if params is not None:
                save_of(path, tone, compute_of(*rd, params))
        return need


def load_centres(path, tone: str, feats: dict | None = None) -> dict | None:
    """Cached slice centres; if missing and feats given, compute and cache them."""
    if is_cached_centre(path, tone):
        try:
            return _load(centre_path(path, tone))
        except (OSError, ValueError):
            pass
    if feats is None:
        return None
    c = psd.slice_centres_of(feats)
    with contextlib.suppress(OSError):
        save_npz(centre_path(path, tone), file_stamp(path, CENTRE_VERSION), c)
    return c


# ---------------------------------------------------------------- per-file entries
def timing_path(path) -> Path:
    return _dir(path) / "timing.json"


def load_timing(path) -> dict | None:
    try:
        j = json.loads(timing_path(path).read_text())
    except (OSError, ValueError):
        return None
    return j["row"] if j.get("stamp") == file_stamp(path) else None


def save_timing(path):
    with entry_lock(path, "timing"):
        if load_timing(path) is None:
            row, _ = timing.file_summary(path)
            save_text(timing_path(path), json.dumps({"stamp": file_stamp(path), "row": row}))


def coinc_path(path) -> Path:
    return _dir(path) / "coinc.npz"


def _coinc_stamp(path, of_results: dict) -> str:
    """File stamp + OF version + the trigger list, so new OF results make the entry stale."""
    trig = coinc.triggers(of_results)
    return json.dumps({**file_stamp(path, COINC_VERSION * 1000 + OF_VERSION),
                       "trig": [round(float(x), 3) for x in trig["t"]]}, sort_keys=True)


def _coinc_fresh(path, stamp: str) -> bool:
    try:
        with np.load(coinc_path(path), allow_pickle=False) as f:
            return str(f["stamp"]) == stamp
    except Exception:
        return False


def is_cached_coinc(path, tones) -> bool:
    return _coinc_fresh(path, _coinc_stamp(path, {tn: load_of(path, tn) for tn in tones}))


def compute_coinc(path, reader, tones, log=print) -> int:
    """Read every tone again and keep it around every OF trigger (coinc). Returns the windows."""
    with entry_lock(path, "coinc"):
        ofr = {tn: load_of(path, tn) for tn in tones}
        stamp = _coinc_stamp(path, ofr)
        if _coinc_fresh(path, stamp):
            return 0
        trig = coinc.triggers(ofr)
        st = coinc.windows(trig)
        out = {"trig_t": trig["t"], "trig_wall": trig["wall"], "trig_snr": trig["snr"], "trig_tone": trig["tone"],
               "win_first": st, "win_t": trig["t"][st], "win_wall": trig["wall"][st],
               "win_pre": np.array(coinc.WIN_PRE), "win_post": np.array(coinc.WIN_POST),
               "tones": np.asarray(list(tones), dtype="U40")}
        if len(st):
            for tn in tones:
                d = ofr[tn]
                if d is None:
                    continue
                dic, z = read_tone(reader, tn)
                out[f"z_{tn}"], out[f"y_{tn}"] = coinc.tone_windows(dic, z, d["f_if"], d["tau"], out["win_t"])
                out["fs"] = np.array(float(dic["fs"]))
        save_npz(coinc_path(path), stamp, out)
    log(f"{Path(path).name}: coincidence windows {len(st)} ({len(trig['t'])} trigger(s)), all tones")
    return len(st)


def load_coinc(path) -> dict | None:
    try:
        with np.load(coinc_path(path), allow_pickle=False) as f:
            return {k: f[k] for k in f.files}
    except (OSError, ValueError):
        return None


SUMMARY_FIELDS = ("tone", "crystal", "LO_frequency", "f_if_Hz", "Gamma_Hz", "dGamma_Hz", "Q", "A2_V2Hz",
                  "bg_V_rtHz", "V_phi_V_per_Phi0", "bg_uPhi0_rtHz", "chi2_ndof", "valid")


def summary_path(path) -> Path:
    return _dir(path) / "fit_summary.csv"


def write_fit_summary(path) -> Path | None:
    """Whole-day Lorentzian fit of every cached tone of a file, with the background in flux units.

    bg_uPhi0_rtHz = bg [V/sqrt(Hz)] / V_Phi * 1e6, V_Phi of settings.SQUID_TABLE valid at the middle
    of the file."""
    cal = squidcal.load_calibration()
    rows = []
    for tone in monitored_tones(path):
        feats = load_tone(path, tone)
        if feats is None:
            continue
        p = psd_from_cache([feats], [(-np.inf, np.inf)])[0]
        try:
            fit = psd.day_fit(feats)
        except Exception:
            continue
        crystal = tonenames.parse_tone(tone)["crystal"]
        vphi = squidcal.vphi(crystal, 0.5 * (p["t_first"] + p["t_last"]), cal)
        rows.append({"tone": tone, "crystal": crystal, "LO_frequency": p["LO_frequency"],
                     "f_if_Hz": f"{fit['fc'][0]:.4f}", "Gamma_Hz": f"{fit['Gamma'][0]:.5f}",
                     "dGamma_Hz": f"{fit['Gamma'][1]:.2e}", "Q": f"{fit['Q'][0]:.4e}",
                     "A2_V2Hz": f"{fit['A'][0] ** 2:.4e}", "bg_V_rtHz": f"{fit['bg'][0]:.4e}",
                     "V_phi_V_per_Phi0": "" if vphi is None else vphi,
                     "bg_uPhi0_rtHz": "" if vphi is None else f"{squidcal.flux_from_v_asd(fit['bg'][0], vphi):.4f}",
                     "chi2_ndof": f"{fit['chi2_ndof']:.3f}", "valid": fit["valid"]})
    if not rows:
        return None
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=SUMMARY_FIELDS)
    w.writeheader()
    w.writerows(rows)
    out = summary_path(path)
    save_text(out, buf.getvalue())
    return out


def summary_stale(path) -> bool:
    out = summary_path(path)
    if not out.exists():
        return True
    tps = [tone_path(path, t) for t in monitored_tones(path)]
    newest = max([Path(settings.SQUID_TABLE).stat().st_mtime] + [p.stat().st_mtime for p in tps if p.exists()])
    return out.stat().st_mtime < newest


def load_fit_summary(path) -> list[dict]:
    try:
        with open(summary_path(path), newline="") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


# ---------------------------------------------------------------- filling and pruning
def update_cache(files, tones=None, log=print, progress=None) -> int:
    """Compute every missing or stale entry of `files` (all monitored tones, or `tones`).
    Returns the number of (file, tone) computed. Files that are not closed are skipped.
    progress(k, n, msg): called before step k of n of each file (timing, the tones, coincidences and
    fit summary); it may raise to stop (a BaseException, e.g. webapp.jobs.Cancelled, is not caught)."""
    n = 0
    for p in files:
        if not gw_handler.is_closed(p):
            log(f"skip {p.name}: not closed (today's file or recently modified)")
            continue
        try:
            if progress:
                progress(0, None, f"{p.name}: timing")
            if load_timing(p) is None:
                log(f"{p.name}: timing")
                save_timing(p)
            reader = open_reader(p)
            tlist = monitored_tones(p) if tones is None else list(tones)
            for k, tone in enumerate(tlist):
                if progress:
                    progress(k + 1, len(tlist) + 2, f"{p.name}: {tone}")
                need = missing(p, tone)
                if need:
                    log(f"{p.name}: {tone} ({', '.join(need)})")
                    try:
                        if compute_missing(p, reader, tone, need):
                            n += 1
                    except Exception as ex:                  # one bad tone must not stop the others
                        log(f"ERROR {p.name} {tone}: {type(ex).__name__}: {ex}")
                        continue
                if not is_cached_centre(p, tone):
                    load_centres(p, tone, load_tone(p, tone))
            if progress:
                progress(len(tlist) + 1, len(tlist) + 2, f"{p.name}: coincidences, fit summary")
            if all(is_cached_of(p, t) for t in tlist) and not is_cached_coinc(p, tlist):
                compute_coinc(p, reader, tlist, log=log)
            if summary_stale(p):
                log(f"{p.name}: fit summary (background in flux units)")
                write_fit_summary(p)
        except Exception as ex:
            log(f"ERROR {p.name}: {type(ex).__name__}: {ex}")
    return n


def _day_folders(root: Path) -> list[Path]:
    """The <ddmmyy...>_gw folders of the cache (real folders directly in it, no links)."""
    return [d for d in sorted(root.glob("*_gw*"))
            if d.is_dir() and not d.is_symlink() and d.resolve().parent == root and date_key(d) != dt.datetime.min]


def _folder_size(d: Path) -> tuple[int, float]:
    """(bytes, last write) of the files in a folder."""
    size, last = 0, 0.0
    for f in d.rglob("*"):
        with contextlib.suppress(OSError):
            st = f.lstat()
            if not f.is_dir():
                size += st.st_size
                last = max(last, st.st_mtime)
    return size, last


def cache_usage() -> dict:
    """Bytes used by the whole cache folder, and the limit."""
    root = cache_dir()
    used = _folder_size(root)[0] if root.is_dir() else 0
    return {"bytes": used, "max_bytes": int(settings.CACHE_MAX_GB * 1e9)}


def prune_cache(max_bytes: int | None = None, keep=(), log=print, now: float | None = None) -> list[str]:
    """Keep the cache under max_bytes (default settings.CACHE_MAX_GB): remove whole day folders, the
    ones written longest ago first, never those of the files in `keep` (the days the daemon keeps).
    Also removes temporary files left by killed writers (older than TMP_MAX_AGE_S).
    Only touches cache_dir()/<ddmmyy...>_gw folders (regenerable from the .gw files), never the
    source data. Returns the removed folder names."""
    root = cache_dir()
    if not root.is_dir():
        return []
    now = time.time() if now is None else now
    max_bytes = int(settings.CACHE_MAX_GB * 1e9) if max_bytes is None else max_bytes
    for d in _day_folders(root):
        for tmp in d.rglob(".*.tmp"):
            with contextlib.suppress(OSError):
                if now - tmp.stat().st_mtime > TMP_MAX_AGE_S:
                    tmp.unlink()
    total = _folder_size(root)[0]
    if total <= max_bytes:
        return []
    protect = {_dir(p).name for p in keep}
    days = [(d, *_folder_size(d)) for d in _day_folders(root) if d.name not in protect]
    days.sort(key=lambda x: x[2])                       # last write: oldest first
    removed = []
    for d, size, last in days:
        if total <= max_bytes:
            break
        shutil.rmtree(d)
        total -= size
        removed.append(d.name)
        log(f"pruned cache {d.name} ({size / 1e6:.0f} MB, last written {dt.datetime.fromtimestamp(last):%Y-%m-%d %H:%M}): "
            f"cache above {max_bytes / 1e9:g} GB")
    return removed
