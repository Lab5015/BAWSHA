"""Paths of the BAW monitor. Every one can be changed with an environment variable.

  BAW_GW_DIR       daily .gw files (read only)            default ~/data/gw_files
  BAW_CACHE_DIR    the shared cache (regenerable)          default ~/.cache/baw_monitor
  BAW_MODE_TABLE   mode table of the run (OF parameters)   default ~/data/runs/Run12/monitoring/mode_table_run12.csv
  BAW_SQUID_TABLE  SQUID gains V_Phi per crystal           default ~/data/runs/Run12/monitoring/squid_calibration.csv
  BAW_CACHE_MAX_GB size limit of the cache (GB): beyond it the daemon removes the days written
                   longest ago                             default 20
  BAW_GRAFANA      Grafana access of the cryostat (JSON: server, user, password; private, not in git)
                                                          default ~/.config/bawsha/grafana.json

There is one cache for everybody: the .gw files are the same for all users (NAS), so every
result is computed once, by whichever process needs it first (daemon or server), and shared.
The run tables are data, not code: they live in the run folder on the NAS (read only from here).
"""
from __future__ import annotations

import os
from pathlib import Path

HOME = Path.home()
RUN_TABLES = HOME / "data" / "runs" / "Run12" / "monitoring"


def _path(var: str, default: Path) -> Path:
    v = os.environ.get(var)
    return Path(v).expanduser() if v else default


GW_DIR = _path("BAW_GW_DIR", HOME / "data" / "gw_files")
CACHE_DIR = _path("BAW_CACHE_DIR", HOME / ".cache" / "baw_monitor")
MODE_TABLE = _path("BAW_MODE_TABLE", RUN_TABLES / "mode_table_run12.csv")
SQUID_TABLE = _path("BAW_SQUID_TABLE", RUN_TABLES / "squid_calibration.csv")
CACHE_MAX_GB = float(os.environ.get("BAW_CACHE_MAX_GB") or 20)
GRAFANA_CONFIG = _path("BAW_GRAFANA", HOME / ".config" / "bawsha" / "grafana.json")
