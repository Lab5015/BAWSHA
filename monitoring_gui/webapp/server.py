"""Web server of the BAW monitor (tornado, already in bawenv).

    cd monitoring_gui && PYTHONPATH=../src:. python -m webapp.server [--port 8050] [--host 127.0.0.1]
or  ./web_server.sh start | stop | restart | status | log

Listens on localhost only by default: open it through the port forwarding of VS Code (Ports tab)
or with  ssh -L 8050:localhost:8050 <user>@<this machine>,  then http://localhost:8050 .
One server for everybody: results and running computations are shared by all the open pages.
It reads the shared cache (bawmon.cache) and the closed .gw files, never today's file.

Computations are jobs (webapp.jobs; GET = state, POST = start, the same inputs give the same job):
    /api/job/<kind>?...     kind: summary, psd, coverage, rms, spec, of, event
    /api/job/stop?id=..     stop a job
Pictures are drawn from a finished job (job=<id>) with the display options of the page:
    /plot/overview  /plot/cryo  /plot/psd  /plot/fitparams  /plot/coverage  /plot/rms  /plot/spec
    /plot/ray  /plot/loud  /plot/ofevent
Other data:  /api/days  /api/overview  /api/span  /api/period/default  /api/period/info  /api/psd/fits
    /api/of/select  /api/ofconfig (GET list, POST upload)  /api/status
Event inspector (interactive, WebAgg):  POST /api/event/view, /api/event/export, /api/event/zip,
    websocket /ws/<view>, /mpl.js, /_images/, /fig/<view>/download.<fmt>
Times are Rome time: 'YYYY-MM-DD HH:MM' (periods), 'YYYY-MM-DD HH:MM:SS[.fff]' (event instant).
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import json
import logging
import math
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import tornado.log
import tornado.web
from tornado.ioloop import IOLoop

from analysis import tones as tonenames
from bawmon import cache, period, settings

from . import an_tabs, banner, dq, event_tab, ofconfig, overview, summary, webagg
from .common import ROME, stamp
from .jobs import JobQueue, Memo

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
GUIDE = HERE.parent / "GUIDA.md"                                        # the user guide, shown at /guide
NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")

POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="req")    # page data and PNGs
JOBS = JobQueue(keep=40, workers=2)                                    # computations, two at a time
CACHE_JOBS = JobQueue(keep=10, workers=1)      # "Add to cache" (minutes per day): own thread, low priority
PLOTS = Memo(600)                                                      # (plot, options) -> PNG
EVENT_VIEWS: dict = {}                                                 # view id -> event_tab.EventView


def clean(x):
    """JSON-safe: NaN/inf -> None, numpy scalars -> python."""
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if isinstance(x, dict):
        return {k: clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    if hasattr(x, "item") and getattr(x, "ndim", 1) == 0:
        return clean(x.item())
    return x


def closed_files() -> dict[str, Path]:
    """Closed daily files by name (sorted by date), the only ones the server opens."""
    return {p.name: p for p in cache.monitored_files(100000)}


async def in_pool(fn, *args):
    return await IOLoop.current().run_in_executor(POOL, fn, *args)


def bad(msg: str):
    return tornado.web.HTTPError(400, msg)


def parse_instant(text: str) -> float:
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return dt.datetime.strptime(text.strip(), fmt).replace(tzinfo=ROME).timestamp()
        except ValueError:
            continue
    raise bad("time format: YYYY-MM-DD HH:MM:SS[.fff] (Rome)")


def fmt_instant(t: float) -> str:
    return f"{dt.datetime.fromtimestamp(t, ROME):%Y-%m-%d %H:%M:%S.%f}"[:-3]


class Base(tornado.web.RequestHandler):
    def set_default_headers(self):
        self.set_header("Cache-Control", "no-cache")

    def json(self, obj, status: int = 200):
        self.set_status(status)
        self.set_header("Content-Type", "application/json; charset=utf-8")
        self.finish(json.dumps(clean(obj), allow_nan=False))

    def png(self, data: bytes):
        self.set_header("Content-Type", "image/png")
        self.finish(data)

    def write_error(self, status_code, **kw):
        exc = kw.get("exc_info", (None, None))[1]
        msg = exc.log_message if isinstance(exc, tornado.web.HTTPError) and exc.log_message else self._reason
        self.json({"error": msg}, status_code)

    # ---------------------------------------------------- arguments
    def files_arg(self, name="files", required=True) -> list[Path]:
        names = [n for n in self.get_argument(name, "").split(",") if n]
        known = closed_files()
        unknown = [n for n in names if n not in known]
        if unknown:
            raise bad(f"not a closed .gw file: {', '.join(unknown)}")
        if required and not names:
            raise bad("no day selected")
        return sorted((known[n] for n in names), key=lambda p: (cache.date_key(p), p.name))

    def period_args(self) -> tuple[float, float]:
        try:
            t0 = summary.parse_time(self.get_argument("from"))
            t1 = summary.parse_time(self.get_argument("to"))
        except ValueError:
            raise bad("format: YYYY-MM-DD HH:MM (Rome time)")
        try:
            summary.check_period(t0, t1)
        except ValueError as e:
            raise bad(str(e))
        return t0, t1

    def cfg_arg(self):
        try:
            return ofconfig.get(self.get_argument("cfg", ""))
        except KeyError:
            raise bad("unknown OF config (upload it again)")

    def num(self, name, default, lo=-math.inf, hi=math.inf, cast=float):
        try:
            v = cast(self.get_argument(name, str(default)))
        except ValueError:
            raise bad(f"bad value for {name}")
        if not lo <= v <= hi:
            raise bad(f"{name} must be in [{lo:g}, {hi:g}]")
        return v

    def flag(self, name, default=False) -> bool:
        return self.get_argument(name, "1" if default else "0") == "1"

    def name_arg(self, name) -> str:
        v = self.get_argument(name, "")
        if not NAME_RE.match(v):
            raise bad(f"bad {name}")
        return v

    def choice(self, name, options, default):
        v = self.get_argument(name, default)
        if v not in options:
            raise bad(f"bad {name}")
        return v

    def vphi_override(self) -> dict:
        out = {}
        for c in tonenames.CRYSTALS:
            v = self.get_argument(f"vphi_{c}", "")
            if v:
                try:
                    out[c] = float(v)
                except ValueError:
                    raise bad("bad V_Phi")
                if not out[c] > 0:
                    raise bad("bad V_Phi")
        return out

    def done_job(self):
        job = find_job(self.get_argument("job", ""))
        if job is None or job.state != "done":
            raise tornado.web.HTTPError(404, "computation not available any more: compute again")
        return job

    async def plot(self, fn, *args):
        """PNG drawn from a finished job, kept in memory per (path, options)."""
        key = (self.request.path, tuple(sorted((k, tuple(v)) for k, v in self.request.arguments.items())))
        data = await in_pool(lambda: PLOTS.get(key, lambda: fn(*args)))
        if data is None:
            raise tornado.web.HTTPError(404, "nothing to draw")
        self.png(data)


class Static(tornado.web.StaticFileHandler):
    def set_extra_headers(self, path):
        self.set_header("Cache-Control", "no-cache")      # always revalidate: an edited file reaches the browser at once


class Index(Base):
    def get(self):
        self.set_header("Content-Type", "text/html; charset=utf-8")
        self.set_header("Cache-Control", "no-cache")
        self.finish((STATIC / "index.html").read_bytes())


class Guide(Base):
    """GUIDA.md as a page (mistune, in bawenv with Jupyter; plain text if missing)."""

    def get(self):
        text = GUIDE.read_text(encoding="utf-8")
        try:
            import mistune
            body = mistune.html(text)
        except ImportError:
            import html
            body = f"<pre>{html.escape(text)}</pre>"
        self.set_header("Content-Type", "text/html; charset=utf-8")
        self.set_header("Cache-Control", "no-cache")
        self.finish(f"""<!DOCTYPE html><html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>BAUSCIA monitor: guida</title>
<link rel="stylesheet" href="/static/style.css"></head>
<body class="guide"><main>{body}</main></body></html>""")


# ======================================================================== days, Overview, banner
class Days(Base):
    async def get(self):
        def work():
            files = list(closed_files().values())
            out = []
            for p in files:
                d = cache._dir(p)
                n = len([f for f in d.glob("*.npz") if f.name.count(".") == 1 and f.name != "coinc.npz"]) \
                    if d.is_dir() else 0
                out.append({"name": p.name, "date": f"{cache.date_key(p):%a %d %b %Y}", "cached_tones": n})
            return {"days": out[::-1], "default": [p.name for p in files[-2:]]}
        days = await in_pool(work)
        days["usage"] = await in_pool(cache.cache_usage)
        self.json(days)


def find_job(job_id: str):
    return JOBS.by_id(job_id) or CACHE_JOBS.by_id(job_id)


def run_cache(job, files: list[Path]) -> dict:
    """Add to cache: everything the daemon computes for a day (Analysis and Data quality), at low priority."""
    with contextlib.suppress(OSError):
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 19)     # this worker thread only (Linux)
    steps = []                                    # per day: timing, its tones, coincidences + fit summary
    for p in files:
        try:
            steps.append(len(cache.monitored_tones(p)) + 2)
        except Exception:                         # unreadable: update_cache logs it and goes on
            steps.append(2)
    total, base = sum(steps), 0
    for i, p in enumerate(files):
        def prog(k, n, msg, i=i, base=base):
            job.progress(base + k, total, f"day {i + 1}/{len(files)}  {msg}")
        cache.update_cache([p], log=lambda m: print(f"add to cache: {m}", flush=True), progress=prog)
        base += steps[i]
    job.progress(total, total, "done")
    return {"files": [p.name for p in files]}


class Overview(Base):
    async def get(self):
        self.json(await in_pool(overview.page, self.files_arg()))


class OverviewPlot(Base):
    async def get(self):
        files = self.files_arg()
        tone = self.name_arg("tone")
        zoom = self.num("zoom", 4, 0.5, 130)
        vphi = self.get_argument("vphi", "")
        try:
            vphi = float(vphi) if vphi else None
        except ValueError:
            raise bad("bad V_Phi")
        if vphi is not None and not vphi > 0:
            raise bad("bad V_Phi")
        flux = self.get_argument("units", "V") == "flux"
        self.png(await in_pool(overview.tone_png, files, tone, zoom, flux, self.flag("centre", True), vphi))


class CryoPlot(Base):
    async def get(self):
        if self.get_argument("from", ""):
            t0, t1 = self.period_args()
            self.png(await in_pool(banner.period_png, t0, t1))
        else:
            self.png(await in_pool(banner.days_png, self.files_arg(required=False)))


class Span(Base):
    async def get(self):
        files = self.files_arg()
        hours = self.num("hours", 4, 0.05, 240)
        self.json(await in_pool(dq.span_info, files, hours))


# ======================================================================== jobs
class Job(Base):
    """GET: state of the job of these inputs ({"state": "none"} if never asked); POST: start it."""

    async def _spec(self, kind):
        a = self
        if kind == "summary":
            t0, t1 = a.period_args()
            cfg = a.cfg_arg()
            key = ("summary",) + await in_pool(summary.period_key, t0, t1, cfg)
            return (key, f"Summary {summary.fmt_time(t0)} → {summary.fmt_time(t1)}",
                    lambda j: summary.run(j, t0, t1, cfg), summary.to_json)
        if kind == "of":
            t0, t1 = a.period_args()
            cfg = a.cfg_arg()
            key = ("of",) + await in_pool(summary.period_key, t0, t1, cfg)
            return (key, f"OF events {summary.fmt_time(t0)} → {summary.fmt_time(t1)}",
                    lambda j: an_tabs.run_of(j, t0, t1, cfg), an_tabs.of_json)
        if kind == "event":
            t = parse_instant(a.get_argument("t", ""))
            pre = a.num("pre", event_tab.event.WIN_PRE, 0.5, 60)
            post = a.num("post", event_tab.event.WIN_POST, 0.5, 60)
            cfg = a.cfg_arg()
            files = await in_pool(period.files_in_period, t - 120, t + 120)
            key = ("event", round(t, 3), pre, post, None if cfg is None else cfg.hash, tuple(stamp(p) for p in files))
            return (key, f"Event {fmt_instant(t)}", lambda j: event_tab.run(j, t, pre, post, cfg), event_tab.summary)
        files = a.files_arg()
        fk = await in_pool(dq.files_key, files)
        if kind == "cache":
            return (("cache", fk), f"Add to cache {len(files)} day(s)", lambda j: run_cache(j, files), None)
        if kind == "psd":
            mode = a.choice("mode", ("all", "chunks"), "all")
            hours, idx = a.num("hours", 4, 0.05, 240), a.num("idx", 0, 0, 10000, int)
            overlay, nblocks = a.flag("overlay"), a.num("nblocks", 1, 1, 64, int)
            fit, fit_hz = a.flag("fit", True), a.num("fithz", 5, 0.5, 50)
            wins, labels = await in_pool(dq.windows, files, mode, hours, idx, overlay)
            key = ("psd", fk, tuple(wins), nblocks, fit, fit_hz)
            return (key, f"PSD {len(files)} day(s)", lambda j: dq.run_psd(j, files, wins, labels, nblocks, fit, fit_hz),
                    dq.psd_json)
        if kind == "coverage":
            every = a.flag("all")
            targets = list(closed_files().values()) if every else files
            key = ("coverage", await in_pool(dq.files_key, targets), fk)
            return (key, f"Timing {len(targets)} file(s)", lambda j: dq.run_coverage(j, targets, files),
                    dq.coverage_json)
        if kind == "rms":
            return (("rms", fk), f"RMS {len(files)} day(s)", lambda j: dq.run_rms(j, files), dq.rms_json)
        if kind == "spec":
            tone = a.get_argument("tone", "all")
            if tone != "all" and not NAME_RE.match(tone):
                raise bad("bad tone")
            nsl = a.num("slice", 60, 1, 2000, int)
            fmin, fmax = a.num("fmin", 0, -131, 131), a.num("fmax", 100, -131, 131)
            if fmax <= fmin:
                raise bad("fmax must be above fmin")
            tones = await in_pool(dq.tones_of, files) if tone == "all" else [tone]
            key = ("spec", fk, tuple(tones), nsl, fmin, fmax)
            return (key, f"Spectrogram {len(files)} day(s)", lambda j: dq.run_spec(j, files, tones, nsl, fmin, fmax),
                    dq.spec_json)
        raise tornado.web.HTTPError(404, "unknown computation")

    async def get(self, kind):
        key, *_ = await self._spec(kind)
        job = (CACHE_JOBS if kind == "cache" else JOBS).get(key)
        self.json(job.status() if job else {"state": "none"})

    async def post(self, kind):
        key, title, fn, to_json = await self._spec(kind)
        if kind == "cache":           # pressed again: check again (a day may have been pruned meanwhile)
            CACHE_JOBS.forget_finished(key)
        self.json((CACHE_JOBS if kind == "cache" else JOBS).submit(key, title, fn, to_json).status())


class JobStop(Base):
    def post(self):
        job = find_job(self.get_argument("id", ""))
        if job is None:
            raise tornado.web.HTTPError(404, "no such computation")
        job.stop()
        self.json(job.status())


# ======================================================================== Data-quality pictures
class PsdPlot(Base):
    async def get(self):
        res = self.done_job().result
        tone = self.name_arg("tone")
        if tone not in res["psd"] or not any(x is not None for x in res["psd"][tone]):
            raise tornado.web.HTTPError(404, "tone not computed")
        await self.plot(dq.psd_png, res, tone, self.flag("zoom", True), self.num("zoomhz", 5, 0.5, 130),
                        self.flag("logy"), self.get_argument("units", "V") == "flux", self.vphi_override())


class PsdFits(Base):
    def get(self):
        res = self.done_job().result
        self.json({"rows": dq.fit_rows(res, self.get_argument("crystal", "rk08"), self.vphi_override()),
                   "fitted": bool(res["fits"])})


class FitParamsPlot(Base):
    async def get(self):
        res = self.done_job().result
        if not res["fits"]:
            raise tornado.web.HTTPError(404, "no fits: compute the PSD with the Lorentzian fit")
        await self.plot(dq.fitparams_png, res, self.get_argument("crystal", "rk08"))


class CoveragePlot(Base):
    async def get(self):
        await self.plot(dq.coverage_png, self.done_job().result)


class RmsPlot(Base):
    async def get(self):
        job = self.done_job()
        res = job.result
        crystal = self.get_argument("crystal", "rk08")
        thr, win = self.num("thr", 20, 1, 100), self.num("win", 31, 5, 601, int)
        key = ("rms", job.id, crystal, thr, win)
        img, info = await in_pool(lambda: PLOTS.get(key, lambda: dq.rms_png(res, crystal, thr, win)))
        if self.get_argument("info", "") == "1":
            self.json(info)
        else:
            self.png(img)


class SpecPlot(Base):
    async def get(self):
        res = self.done_job().result
        tone = self.name_arg("tone")
        if res["res"].get(tone) is None:
            raise tornado.web.HTTPError(404, "tone not computed")
        half = self.num("half", 4, 0.5, 60) if self.flag("only", True) else None
        await self.plot(dq.spec_png, res, tone, half, self.flag("rel"), self.flag("centre", True))


# ======================================================================== Analysis pictures
class RayPlot(Base):
    async def get(self):
        res = self.done_job().result
        tone = self.name_arg("tone")
        row = next((d for d in res["rows"] if d["tone"] == tone), None)
        if row is None or not row["n"]:
            raise tornado.web.HTTPError(404, "no data for this tone in the period")
        await self.plot(an_tabs.ray_png, row, res["info"], self.num("ratio", 1.3, 1.0001, 100), self.num("p", 1e-3, 0, 1))


class LoudPlot(Base):
    async def get(self):
        t0, t1 = self.period_args()
        await self.plot(an_tabs.loud_png, t0, t1, self.name_arg("tone"))


class OfSelect(Base):
    def get(self):
        res = self.done_job().result
        sel = an_tabs.of_select(res, self.get_argument("crystal", "rk08"), self.num("thr", 5, 0, 1e4),
                                self.num("nmax", 30, 1, 500, int), self.choice("sort", an_tabs.OF_SORTS, "absolute time"))
        self.json({**sel, "n_all": len(res["events"])})


class OfEventPlot(Base):
    async def get(self):
        res = self.done_job().result
        if not res["events"]:
            raise tornado.web.HTTPError(404, "no events")
        i = self.num("i", 0, 0, len(res["events"]) - 1, int)
        await self.plot(an_tabs.of_event_png, res, i, self.num("thr", 5, 0, 1e4))


# ======================================================================== Event inspector
def _show_arg(h: Base) -> set:
    return {k for k in h.get_argument("show", "z,y").split(",") if k in ("i", "q", "z", "y")}


class EventView(Base):
    """Create (or update) the interactive figure of an event job for one page (view id)."""

    async def post(self):
        job = self.done_job()
        vid = self.name_arg("vid")
        v = EVENT_VIEWS.get(vid)
        if v is None or v.job_id != job.id or webagg.get(vid) is None:
            v = event_tab.EventView(vid, job.id, job.result)
            EVENT_VIEWS[vid] = v
            for k in [k for k in EVENT_VIEWS if webagg.get(k) is None]:     # views closed for inactivity
                del EVENT_VIEWS[k]
        crystal = self.get_argument("crystal", "")
        if crystal in ("rk08", "rk27", "tb", "other"):
            v.crystal = crystal
        v.show = _show_arg(self)
        v.map = self.flag("map", True)
        v.thr = self.num("thr", 5, 0.5, 1e4)
        v.width = self.num("width", 1400, 400, 4000, int)
        await in_pool(v.redraw)
        self.json(v.state())


class EventExport(Base):
    async def get(self):
        res = self.done_job().result
        name = self.get_argument("name", "")
        if name != "map" and name not in res["data"]:
            raise bad("click a panel (or the coincidence map) to select it")
        kind = self.choice("kind", ("png", "txt"), "png")
        thr = self.num("thr", 5, 0.5, 1e4)
        if kind == "png":
            data = await in_pool(event_tab.panel_png, res, name, thr, _show_arg(self))
            self.set_header("Content-Type", "image/png")
        else:
            data = (await in_pool(event_tab.panel_txt, res, name)).encode()
            self.set_header("Content-Type", "text/plain; charset=utf-8")
        self.set_header("Content-Disposition", f'attachment; filename="{event_tab.tag(res)}_{name}.{kind}"')
        self.finish(data)


class EventZip(Base):
    async def get(self):
        job = self.done_job()
        view = EVENT_VIEWS.get(self.get_argument("vid", ""))
        data = await in_pool(event_tab.zip_all, job.result, view if view and view.job_id == job.id else None,
                             self.num("thr", 5, 0.5, 1e4), _show_arg(self))
        self.set_header("Content-Type", "application/zip")
        self.set_header("Content-Disposition", f'attachment; filename="{event_tab.tag(job.result)}.zip"')
        self.finish(data)


# ======================================================================== period, OF config, status
class PeriodDefault(Base):
    async def get(self):
        self.json(await in_pool(summary.default_period))


class PeriodInfo(Base):
    async def get(self):
        t0, t1 = self.period_args()
        self.json(await in_pool(summary.period_info, t0, t1))


class OfConfig(Base):
    def get(self):
        self.json({"configs": ofconfig.listing()})

    async def post(self):
        try:
            cfg = await in_pool(ofconfig.save, self.get_argument("name", "config.csv"), self.request.body)
        except Exception as e:              # the checks of OFConfig: any failure means a bad file
            raise bad(f"not a valid config file: {e}")
        self.json(ofconfig.describe(cfg))


class Status(Base):
    def get(self):
        log = cache.cache_dir() / "daemon.log"
        try:
            last = log.read_text().rstrip().splitlines()[-1]
        except (OSError, IndexError):
            last = ""
        self.json({"jobs": [{k: v for k, v in j.status().items() if k != "result"} for j in JOBS.running() + CACHE_JOBS.running()],
                   "daemon_last": last, "gw_dir": str(settings.GW_DIR), "cache_dir": str(cache.cache_dir()),
                   "now": f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}"})


def make_app() -> tornado.web.Application:
    return tornado.web.Application([
        (r"/", Index),
        (r"/guide", Guide),
        (r"/api/days", Days),
        (r"/api/overview", Overview),
        (r"/api/span", Span),
        (r"/api/period/default", PeriodDefault),
        (r"/api/period/info", PeriodInfo),
        (r"/api/job/stop", JobStop),
        (r"/api/job/([a-z]+)", Job),
        (r"/api/psd/fits", PsdFits),
        (r"/api/of/select", OfSelect),
        (r"/api/ofconfig", OfConfig),
        (r"/api/event/view", EventView),
        (r"/api/event/export", EventExport),
        (r"/api/event/zip", EventZip),
        (r"/api/status", Status),
        (r"/plot/overview", OverviewPlot),
        (r"/plot/cryo", CryoPlot),
        (r"/plot/psd", PsdPlot),
        (r"/plot/fitparams", FitParamsPlot),
        (r"/plot/coverage", CoveragePlot),
        (r"/plot/rms", RmsPlot),
        (r"/plot/spec", SpecPlot),
        (r"/plot/ray", RayPlot),
        (r"/plot/loud", LoudPlot),
        (r"/plot/ofevent", OfEventPlot),
        *webagg.handlers(),
        (r"/static/(.*)", Static, {"path": str(STATIC)}),
    ], compress_response=True, static_hash_cache=False)    # edited static files reach the browsers at once


async def serve(host: str, port: int):
    app = make_app()
    app.listen(port, address=host)
    print(f"BAW monitor: http://{host}:{port}  (data {settings.GW_DIR}, cache {cache.cache_dir()})", flush=True)
    await asyncio.Event().wait()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1", help="address to listen on (default: localhost only)")
    ap.add_argument("--port", type=int, default=8050)
    ap.add_argument("--access-log", action="store_true", help="log every request (default: only errors)")
    a = ap.parse_args(argv)
    tornado.log.enable_pretty_logging()
    logging.getLogger("tornado.access").setLevel(logging.INFO if a.access_log else logging.WARNING)
    asyncio.run(serve(a.host, a.port))


if __name__ == "__main__":
    main()
