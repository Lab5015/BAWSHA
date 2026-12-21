"""BAW monitor: server-side part of the monitoring web app (cache, daemon, analysis over a period).

The calculations live in the BAWSHA library `analysis` (src/analysis); this package only keeps
their results on disk (cache), fills the cache in the background (daemon) and combines the
cached results over a time interval (period).

Modules
-------
settings   paths: daily .gw files, the shared cache, the run tables (mode table, SQUID calibration)
squidcal   SQUID gain V_Phi per crystal and time, conversion of voltage spectra to flux
cache      one shared cache of per-(file, tone) results; atomic writes, one lock per entry
daemon     background filling of the cache (python -m bawmon.daemon)
period     distributions and optimum-filter events of every tone over [t0, t1]

Ported from the BAW monitor GUI (repo sloppate, gui/src: gwcache, cache_daemon, gwperiod,
squid, commit 391a55c).
"""
