"""Cryostat temperatures (mixing chamber, cold plate) from the Grafana of the Proteox olaf. Read only.

Access: proteox_grafana.ProteoxGrafana (Grafana /api/ds/query on the oi.DECS database, SELECT only).
Server and credentials in settings.GRAFANA_CONFIG (default ~/.config/bawsha/grafana.json, private,
not in git):  {"server": "olaf", "user": "...", "password": "..."}
Values are averaged over EVERY (1 min) by the database. Temperatures in K.

Per day file the series over the file's time span is cached in <cache>/<file>_gw/cryo.csv once the
span is over (closed files do not change); periods are fetched on request.

    df = cryo.day_series(path, t_first, t_last)     # DataFrame, columns mc, cp [K], index unix s
    df = cryo.fetch(t0, t1)

Ported from the BAW monitor GUI (repo sloppate, gui/src/cryo.py, commit 391a55c).
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import numpy as np
import pandas as pd

from . import cache, settings

CHANNELS = {"mc": "mixing chamber", "cp": "cold plate"}
EVERY = "1min"
CRYO_VERSION = 2

_client = None
_lock = threading.Lock()            # one Grafana session, one request at a time


def client():
    global _client
    if _client is None:
        from .proteox_grafana import ProteoxGrafana
        p = Path(settings.GRAFANA_CONFIG)
        if not p.exists():
            raise FileNotFoundError(f"missing {p} (server, user, password of Grafana)")
        c = json.loads(p.read_text())
        _client = ProteoxGrafana(c.get("server", "olaf"), user=c["user"], password=c["password"], timeout=60)
    return _client


def fetch(t0: float, t1: float, every: str = EVERY) -> pd.DataFrame:
    """MC and CP between unix times t0, t1: DataFrame (index unix s, columns mc, cp in K)."""
    global _client
    rome = "Europe/Rome"
    a = pd.Timestamp(t0, unit="s", tz="UTC").tz_convert(rome)
    b = pd.Timestamp(t1, unit="s", tz="UTC").tz_convert(rome)
    with _lock:
        try:
            df = client().get(list(CHANNELS.values()), a, b, every=every)
        except Exception:
            _client = None                  # a new login next time (expired session, network)
            raise
    df.columns = list(CHANNELS)
    df.index = ((df.index.tz_convert("UTC").tz_localize(None) - pd.Timestamp(0)) / pd.Timedelta("1s")
                if len(df) else pd.Index([], dtype=float))
    df.index.name = "t"
    return df


def _cache_path(path) -> Path:
    return cache._dir(path) / "cryo.csv"


def day_series(path, t_first: float, t_last: float, margin: float = 120.0) -> pd.DataFrame:
    """Temperatures over one day file (t_first..t_last, unix s); cached once the span is over."""
    p = _cache_path(path)
    a, b = t_first - margin, t_last + margin
    if p.exists():
        try:
            meta = json.loads(p.read_text().splitlines()[0][1:])
            if meta.get("version") == CRYO_VERSION and meta.get("a", np.inf) <= a and meta.get("b", -np.inf) >= b:
                df = pd.read_csv(p, comment="#", index_col="t")
                return df[(df.index >= a) & (df.index <= b)]
        except (OSError, ValueError, IndexError):
            pass
    df = fetch(a, b)
    if b < time.time() - 600 and len(df):
        head = "#" + json.dumps({"version": CRYO_VERSION, "a": a, "b": b, "every": EVERY}) + "\n"
        cache.save_text(p, head + df.to_csv())
    return df
