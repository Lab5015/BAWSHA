#!/usr/bin/env python
"""Tests of the shared cache (bawmon.cache): concurrent writers, locks, guard on the cache folder,
pruning. No .gw file is needed: the cache and a fake data folder live in a temporary folder.

Run from monitoring_gui/:

    PYTHONPATH=../src:. python tests/test_cache.py
"""
import json
import multiprocessing as mp
import os
import tempfile
import time
from pathlib import Path

import numpy as np

from bawmon import cache, settings

N_PROC, N_WRITES = 6, 40


def _setup(tmp: Path):
    """Fake data folder with one 'closed' .gw file (old mtime) and a cache folder next to it."""
    gw = tmp / "data" / "gw_files"
    gw.mkdir(parents=True)
    f = gw / "011226.gw"
    f.write_bytes(b"x" * 100)
    os.utime(f, (time.time() - 3600, time.time() - 3600))
    settings.GW_DIR, settings.CACHE_DIR = gw, tmp / "cache"
    return f


def _writer(cache_dir, gw_dir, src, k):
    settings.GW_DIR, settings.CACHE_DIR = Path(gw_dir), Path(cache_dir)
    for j in range(N_WRITES):
        a = np.full(200_000, k * 1000 + j, np.int32)          # ~0.8 MB: the write takes a while
        cache.save_npz(cache.tone_path(src, "rk08_3A"), cache.file_stamp(src), {"a": a})


def _reader(cache_dir, gw_dir, src, until, q):
    settings.GW_DIR, settings.CACHE_DIR = Path(gw_dir), Path(cache_dir)
    p, n, bad = cache.tone_path(src, "rk08_3A"), 0, 0
    while time.time() < until:
        if p.exists():
            try:
                with np.load(p) as d:
                    a = d["a"]
                    ok = a.size == 200_000 and np.all(a == a[0]) and json.loads(str(d["stamp"]))["size"] == 100
            except Exception:
                ok = False
            n += 1
            bad += not ok
    q.put((n, bad))


def test_concurrent_writers():
    """Several processes rewrite the same entry while another reads it: every read sees a complete,
    consistent file (one writer's array, never a mix or a truncated file) and no temporary file is left."""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        src = _setup(tmp)
        ctx = mp.get_context("fork")
        q = ctx.Queue()
        args = (str(settings.CACHE_DIR), str(settings.GW_DIR), str(src))
        rd = ctx.Process(target=_reader, args=args + (time.time() + 8, q))
        rd.start()
        ws = [ctx.Process(target=_writer, args=args + (k,)) for k in range(N_PROC)]
        for w in ws:
            w.start()
        for w in ws:
            w.join()
            assert w.exitcode == 0
        rd.join()
        n, bad = q.get()
        assert n > 50 and bad == 0, (n, bad)
        d = cache.tone_path(src, "rk08_3A").parent
        assert sorted(x.name for x in d.iterdir()) == ["rk08_3A.npz"], list(d.iterdir())
        assert cache.is_cached(src, "rk08_3A")
        assert oct(cache.tone_path(src, "rk08_3A").stat().st_mode & 0o777) == "0o644"


def test_failed_write_keeps_old():
    """An error while writing leaves the previous entry untouched and removes the temporary file."""
    with tempfile.TemporaryDirectory() as td:
        src = _setup(Path(td))
        target = cache.timing_path(src)
        cache.save_text(target, "old")

        def boom(fh):
            fh.write(b"half")
            raise RuntimeError("disk full")
        try:
            cache.atomic_write(target, boom)
        except RuntimeError:
            pass
        else:
            raise AssertionError("no error raised")
        assert target.read_text() == "old"
        assert [x.name for x in target.parent.iterdir() if x.name.endswith(".tmp")] == []


def _locked_increment(cache_dir, gw_dir, src, n):
    settings.GW_DIR, settings.CACHE_DIR = Path(gw_dir), Path(cache_dir)
    counter = Path(cache_dir) / "counter"
    for _ in range(n):
        with cache.entry_lock(src, "rk08_3A"):
            v = int(counter.read_text()) if counter.exists() else 0
            time.sleep(0.001)                                  # widen the race window
            counter.write_text(str(v + 1))


def test_entry_lock_processes():
    """Read-modify-write under entry_lock from several processes loses no update."""
    with tempfile.TemporaryDirectory() as td:
        src = _setup(Path(td))
        ctx = mp.get_context("fork")
        args = (str(settings.CACHE_DIR), str(settings.GW_DIR), str(src), 50)
        ps = [ctx.Process(target=_locked_increment, args=args) for _ in range(4)]
        for p in ps:
            p.start()
        for p in ps:
            p.join()
        assert int((settings.CACHE_DIR / "counter").read_text()) == 200


def test_entry_lock_threads():
    """entry_lock also excludes two threads of the same process (web server)."""
    import threading
    with tempfile.TemporaryDirectory() as td:
        src = _setup(Path(td))
        inside, overlap = [0], [False]

        def work():
            for _ in range(30):
                with cache.entry_lock(src, "coinc"):
                    inside[0] += 1
                    overlap[0] |= inside[0] > 1
                    time.sleep(0.001)
                    inside[0] -= 1
        ts = [threading.Thread(target=work) for _ in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        assert not overlap[0]


def test_stale_entry():
    """An entry becomes stale when the source file changes (size or mtime) or the version changes."""
    with tempfile.TemporaryDirectory() as td:
        src = _setup(Path(td))
        cache.save_npz(cache.ray_path(src, "tb_3C"), cache.file_stamp(src, cache.RAY_VERSION), {"a": np.zeros(3)})
        assert cache.is_cached_ray(src, "tb_3C") and not cache.is_cached_of(src, "tb_3C")
        assert cache.missing(src, "tb_3C") == ["feat", "of"]
        os.utime(src, (time.time() - 1800, time.time() - 1800))
        assert not cache.is_cached_ray(src, "tb_3C")


def test_cache_dir_guard():
    """The cache folder is refused inside the data folder (prune_cache deletes folders)."""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        _setup(tmp)
        for bad in (tmp / "data", tmp / "data" / "cache", tmp / "data" / "gw_files" / "c"):
            settings.CACHE_DIR = bad
            try:
                cache.cache_dir()
            except RuntimeError:
                continue
            raise AssertionError(f"accepted {bad}")
        settings.CACHE_DIR = tmp / "cache"
        assert cache.cache_dir() == (tmp / "cache").resolve()


def test_prune():
    """Above the size limit whole day folders go, the ones written longest ago first, except those
    kept by the daemon; other folders and files stay; old temporary files go anyway."""
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        root = settings.CACHE_DIR
        now = time.mktime((2026, 12, 21, 12, 0, 0, 0, 0, -1))
        written = {"011026_gw": 1, "151226_gw": 2, "201226_gw": 3, "notaday_gw": 0}   # days ago
        for name, ago in written.items():
            (root / name).mkdir(parents=True)
            f = root / name / "tb_3C.npz"
            f.write_bytes(b"x" * 1000)
            os.utime(f, (now - ago * 86400, now - ago * 86400))
        old_tmp, new_tmp = root / "201226_gw" / ".tb_3C.npz.abc.tmp", root / "201226_gw" / ".rk08_3A.npz.def.tmp"
        old_tmp.write_bytes(b"x")
        new_tmp.write_bytes(b"x")
        os.utime(old_tmp, (now - 7200, now - 7200))
        os.utime(new_tmp, (now - 60, now - 60))
        (root / "daemon.log").write_text("log")
        quiet = dict(log=lambda m: None, now=now)
        assert cache.prune_cache(10_000, **quiet) == []                  # under the limit: only the old tmp goes
        assert not old_tmp.exists() and new_tmp.exists()
        # 4004 bytes in all: down to 2500 -> two day folders go; 151226 is kept (the daemon's), so 011026, 201226
        removed = cache.prune_cache(2500, keep=[Path("151226.gw")], **quiet)
        assert removed == ["011026_gw", "201226_gw"], removed
        assert sorted(p.name for p in root.iterdir()) == ["151226_gw", "daemon.log", "notaday_gw"]
        u = cache.cache_usage()
        assert u["bytes"] == 2003 and u["max_bytes"] == int(settings.CACHE_MAX_GB * 1e9)


if __name__ == "__main__":
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        t0 = time.time()
        fn()
        print(f"{name}: passed ({time.time() - t0:.1f} s)")
