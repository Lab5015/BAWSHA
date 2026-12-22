"""Background filling of the shared cache: the last N closed days, all non-'nada' tones.

Started and stopped with monitoring_gui/cache_daemon.sh (start | stop | status | log), or directly:
    cd monitoring_gui && PYTHONPATH=../src:. python -m bawmon.daemon            # last 2 days, every 15 min
    ... python -m bawmon.daemon --once                                          # fill once and exit
    ... python -m bawmon.daemon --once --files 191226.gw 201226.gw              # these days

One daemon for everybody: a second one exits at once (lock on daemon.lock in the cache folder).
It lowers its own priority (nice 19), processes one tone at a time and never opens a file that is
not closed (today's, or modified in the last 5 minutes). When its code changes (bawmon or the
BAWSHA library) it restarts itself, so it never writes entries computed by old code.
Log: <cache>/daemon.log ; pid: <cache>/daemon.pid
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import os
import sys
import time
from pathlib import Path

from . import cache, settings

HERE = Path(__file__).resolve().parent
SRC = HERE.parent.parent / "src"
CODE_DIRS = (HERE, SRC / "analysis", SRC / "rw", SRC / "process")
LOGFILE: Path | None = None


def log(msg: str):
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(line, flush=True)
    if LOGFILE is not None:
        with open(LOGFILE, "a") as f:
            f.write(line + "\n")


def code_mtime() -> float:
    """Latest modification time of the python sources the daemon uses."""
    return max(f.stat().st_mtime for d in CODE_DIRS for f in d.glob("*.py"))


def code_changed(started: float, settle: float = 120.0) -> bool:
    """Code newer than at start, and untouched for `settle` s (not in the middle of an edit)."""
    m = code_mtime()
    return m > started and time.time() - m > settle


def single_instance(root: Path):
    """Exclusive lock held for the life of the process; None if another daemon holds it."""
    fh = open(root / "daemon.lock", "a")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    return fh


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=2, help="number of most recent closed days to keep cached")
    ap.add_argument("--interval", type=float, default=900, help="seconds between checks")
    ap.add_argument("--max-gb", type=float, default=settings.CACHE_MAX_GB,
                    help="size limit of the cache (GB): beyond it the days written longest ago are removed "
                         "(default BAW_CACHE_MAX_GB or %(default)g)")
    ap.add_argument("--once", action="store_true", help="fill the cache once and exit")
    ap.add_argument("--files", nargs="+", help="cache these closed files (names) instead of the last N days")
    a = ap.parse_args(argv)
    global LOGFILE
    root = cache.cache_dir()
    root.mkdir(parents=True, exist_ok=True)
    lock = single_instance(root)          # closed on exec (non-inheritable): the restarted daemon takes it again
    if lock is None:
        print(f"another cache daemon is running (lock {root / 'daemon.lock'}); exiting")
        return
    LOGFILE = root / "daemon.log"
    (root / "daemon.pid").write_text(str(os.getpid()))
    os.nice(19)
    log(f"started: data {settings.GW_DIR}, cache {root}, days {a.days}, interval {a.interval:g} s, "
        f"limit {a.max_gb:g} GB")
    started = code_mtime()
    while True:
        if code_changed(started):            # code changed: restart with the new code (same pid)
            log("source code changed: restarting the daemon")
            lock.close()
            os.execv(sys.executable, [sys.executable, "-m", "bawmon.daemon"] + sys.argv[1:])
        if a.files:
            want = set(a.files)
            files = [p for p in cache.closed_gw_files() if p.name in want]
        else:
            files = cache.monitored_files(a.days)
        t = time.time()
        n = cache.update_cache(files, log=log)
        if n:
            log(f"cached {n} tone(s) for {[p.name for p in files]} in {time.time() - t:.0f} s")
        cache.prune_cache(int(a.max_gb * 1e9), keep=files, log=log)
        if a.once:
            break
        for _ in range(int(a.interval // 10)):    # sleep in steps, to notice code changes soon
            time.sleep(10)
            if code_changed(started):
                break


if __name__ == "__main__":
    main()
