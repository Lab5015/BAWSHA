"""Optimum-filter config files uploaded from the page (CSV like the mode table: tone, LO_frequency,
f_if_Hz, Gamma_Hz [, T_mK, valid]; see bawmon.period.OFConfig).

They are kept in <cache>/of_configs/<hash>_<name>.csv (shared by everybody, small) and named in the
requests by their hash. The filter with a config is rerun on the raw data for the tones in the file
and cached under <cache>/<day>_gw/of_custom/<hash>/ (bawmon.period).
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from bawmon import cache
from bawmon.period import OFConfig

MAX_BYTES = 1_000_000
HASH_RE = re.compile(r"^[0-9a-f]{10}$")


def folder() -> Path:
    return cache.cache_dir() / "of_configs"


def save(name: str, raw: bytes) -> OFConfig:
    """Check and store an uploaded file; returns its OFConfig (ValueError if not valid)."""
    if len(raw) > MAX_BYTES:
        raise ValueError("file larger than 1 MB")
    h = hashlib.sha1(raw).hexdigest()[:10]
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", Path(name or "config.csv").name)[:80] or "config.csv"
    if not safe.endswith(".csv"):
        safe += ".csv"
    existing = list(folder().glob(f"{h}_*.csv"))
    if existing:
        return OFConfig(existing[0])
    tmp = folder() / f".{h}.check.csv"
    cache.atomic_write(tmp, lambda fh: fh.write(raw))
    try:
        cfg = OFConfig(tmp)                 # raises ValueError on a bad file
    except Exception as e:
        tmp.unlink(missing_ok=True)
        raise ValueError(str(e).replace(tmp.name, safe)) from e
    final = folder() / f"{h}_{safe}"
    tmp.replace(final)
    return OFConfig(final)


def get(h: str | None) -> OFConfig | None:
    """The config of hash h ('' or None: default parameters). KeyError if unknown."""
    if not h:
        return None
    if not HASH_RE.match(h):
        raise KeyError(h)
    found = list(folder().glob(f"{h}_*.csv"))
    if not found:
        raise KeyError(h)
    return OFConfig(found[0])


def describe(cfg: OFConfig | None) -> dict | None:
    if cfg is None:
        return None
    return {"hash": cfg.hash, "name": cfg.path.name.split("_", 1)[1], "tones": cfg.tones}


def listing() -> list[dict]:
    out = []
    for p in sorted(folder().glob("*.csv"), key=lambda p: -p.stat().st_mtime):
        if p.name.startswith("."):
            continue
        try:
            out.append(describe(OFConfig(p)))
        except Exception:
            continue
    return out
