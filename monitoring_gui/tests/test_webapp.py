#!/usr/bin/env python
"""Tests of the web server (webapp): shared memo and jobs, input checks of the API, OF config upload,
interactive figures (WebAgg), JSON without NaN.
No .gw data are read: a fake data folder and cache live in a temporary folder.

Run from monitoring_gui/:

    PYTHONPATH=../src:. python tests/test_webapp.py
"""
import asyncio
import json
import os
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from bawmon import settings
from webapp import jobs, server


def test_memo_one_computation():
    """Concurrent requests for one key compute it once; None is not kept."""
    m = jobs.Memo(4)
    calls = []

    def make():
        calls.append(1)
        time.sleep(0.2)
        return 42
    th = [threading.Thread(target=m.get, args=("k", make)) for _ in range(8)]
    [t.start() for t in th]
    [t.join() for t in th]
    assert len(calls) == 1 and m.get("k", make) == 42
    n = []
    assert m.get("none", lambda: n.append(1)) is None
    m.get("none", lambda: n.append(1))
    assert len(n) == 2
    for k in range(10):
        m.get(k, lambda: 0)
    assert len(m._d) == 4


def test_jobs_shared_stop_redo():
    """Same key -> same job and result; a stopped or failed job is redone on the next request."""
    q = jobs.JobQueue(keep=3)

    def slow(job):
        for i in range(50):
            job.progress(i, 50, f"step {i}")
            time.sleep(0.02)
        return {"ok": True}
    a = q.submit("p1", "t", slow)
    assert q.submit("p1", "t", slow) is a
    time.sleep(0.1)
    a.stop()
    for _ in range(100):
        if a.state not in ("queued", "running"):
            break
        time.sleep(0.02)
    assert a.state == "cancelled"
    b = q.submit("p1", "t", lambda job: {"ok": 1})
    assert b is not a
    for _ in range(100):
        if b.state == "done":
            break
        time.sleep(0.02)
    assert b.status()["result"] == {"ok": 1} and q.submit("p1", "t", slow) is b

    def bad(job):
        raise RuntimeError("boom")
    c = q.submit("p2", "t", bad)
    for _ in range(100):
        if c.state == "error":
            break
        time.sleep(0.02)
    assert c.state == "error" and "boom" in c.error and q.submit("p2", "t", slow) is not c


def test_jobs_forget_and_stop_through_except():
    """forget_finished drops only a finished job; Stop gets through an `except Exception` of the
    computation (update_cache keeps going on a bad tone that way)."""
    q = jobs.JobQueue(keep=3)

    def wait(job, states=("done", "cancelled", "error")):
        for _ in range(200):
            if job.state in states:
                return
            time.sleep(0.02)

    def tolerant(job):
        for i in range(200):
            try:
                job.progress(i, 200, "")
                time.sleep(0.02)
            except Exception:
                continue
        return "finished"
    a = q.submit("k", "t", tolerant)
    wait(a, ("running",))
    q.forget_finished("k")
    assert q.submit("k", "t", tolerant) is a          # running: kept
    a.stop()
    wait(a)
    assert a.state == "cancelled", a.state
    d = q.submit("d", "t", lambda job: 1)
    wait(d)
    assert q.submit("d", "t", lambda job: 2) is d
    q.forget_finished("d")
    e = q.submit("d", "t", lambda job: 2)
    wait(e)
    assert e is not d and e.result == 2


def test_clean_json():
    s = json.dumps(server.clean({"a": float("nan"), "b": [1.0, float("inf")], "c": "x"}), allow_nan=False)
    assert json.loads(s) == {"a": None, "b": [1.0, None], "c": "x"}


def test_webagg_download():
    """An interactive figure is registered under its id and downloadable as drawn; idle views are dropped."""
    from webapp import webagg
    v = webagg.Interactive("t-1")
    ax = v.figure.add_subplot()
    ax.plot([0, 1], [0, 1])
    assert webagg.get("t-1") is v and webagg.get("nope") is None
    import io
    buf = io.BytesIO()
    v.figure.savefig(buf, format="png")
    assert buf.getvalue()[:4] == b"\x89PNG"
    v.last_seen -= webagg.IDLE_S + 1
    with webagg._LOCK:
        webagg._prune()
    assert webagg.get("t-1") is None


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _get(url, method="GET"):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method=method)) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_api_checks():
    """Only closed .gw files of the data folder, plain tone names, well-formed periods are accepted."""
    with tempfile.TemporaryDirectory() as td:
        gw = Path(td) / "data" / "gw_files"
        gw.mkdir(parents=True)
        for name, age in (("191226.gw", 3600), ("201226.gw", 3600), ("211226.gw", 0)):   # the last one is open
            f = gw / name
            f.write_bytes(b"x")
            os.utime(f, (time.time() - age, time.time() - age))
        settings.GW_DIR, settings.CACHE_DIR = gw, Path(td) / "cache"
        port = _free_port()
        loop = asyncio.new_event_loop()

        def run():
            asyncio.set_event_loop(loop)
            server.make_app().listen(port, address="127.0.0.1")
            loop.run_forever()
        threading.Thread(target=run, daemon=True).start()
        time.sleep(0.5)
        b = f"http://127.0.0.1:{port}"
        st, body = _get(f"{b}/api/days")
        j = json.loads(body)
        assert st == 200 and [d["name"] for d in j["days"]] == ["201226.gw", "191226.gw"], j
        assert j["default"] == ["191226.gw", "201226.gw"]
        for q in ("files=211226.gw&tone=tb_3C",            # open file
                  "files=../../etc/passwd&tone=tb_3C",
                  "files=191226.gw&tone=../tb_3C",
                  "files=191226.gw&tone=tb_3C&zoom=x",
                  "files=191226.gw&tone=tb_3C&vphi=-1"):
            st, body = _get(f"{b}/plot/overview?{q}")
            assert st == 400 and "error" in json.loads(body), (q, st, body)
        for q in ("from=2026-12-19&to=2026-12-20%2010:00", "from=2026-12-20%2010:00&to=2026-12-19%2010:00",
                  "from=2026-10-01%2000:00&to=2026-12-01%2000:00",
                  "from=2026-12-19%2010:00&to=2026-12-19%2012:00&cfg=0123456789"):       # unknown OF config
            for kind in ("summary", "of"):
                st, body = _get(f"{b}/api/job/{kind}?{q}", "POST")
                assert st == 400 and "error" in json.loads(body), (kind, q, st, body)
        st, body = _get(f"{b}/api/job/summary?from=2026-12-19%2010:00&to=2026-12-19%2012:00")
        assert st == 200 and json.loads(body) == {"state": "none"}
        for q in ("job/psd?files=211226.gw", "job/psd?files=191226.gw&nblocks=0", "job/psd?files=191226.gw&mode=x",
                  "job/spec?files=191226.gw&fmin=10&fmax=5", "job/spec?files=191226.gw&tone=../x",
                  "job/event?t=2026-12-19", "job/event?t=2026-12-19%2010:00:00&pre=100"):
            st, body = _get(f"{b}/api/{q}", "POST")
            assert st == 400 and "error" in json.loads(body), (q, st, body)
        for q in ("api/job/nothing?files=191226.gw", "api/job/stop?id=nope", "plot/psd?job=nope&tone=tb_3C",
                  "api/of/select?job=nope", "api/event/export?job=nope&name=map"):
            st, body = _get(f"{b}/{q}", "POST" if "stop" in q else "GET")
            assert st == 404, (q, st, body)
        st, body = _get(f"{b}/api/event/view?job=nope&vid=v1", "POST")
        assert st == 404, body
        # OF config upload: a bad file is refused, a good one is listed and accepted by the period jobs
        def post(url, data):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, data=data, method="POST")) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        st, j = post(f"{b}/api/ofconfig?name=bad.csv", b"a,b\n1,2\n")
        assert st == 400 and "bad.csv" in j["error"] and ".check" not in j["error"], j
        good = b"tone,LO_frequency,f_if_Hz,Gamma_Hz,T_mK,valid\ntb_3C,4993020,37.2,0.15,200,True\n"
        st, j = post(f"{b}/api/ofconfig?name=my%20cfg.csv", good)
        assert st == 200 and j["tones"] == ["tb_3C"] and j["name"] == "my_cfg.csv", j
        st, body = _get(f"{b}/api/ofconfig")
        assert [c["hash"] for c in json.loads(body)["configs"]] == [j["hash"]]
        st, body = _get(f"{b}/api/job/summary?from=2026-12-19%2010:00&to=2026-12-19%2012:00&cfg={j['hash']}")
        assert st == 200 and json.loads(body) == {"state": "none"}, body
        for u in ("mpl.js", "_images/home.png", "mpl_css/mpl.css", "static/app.js", "static/dq.js", "static/an.js"):
            st, _ = _get(f"{b}/{u}")
            assert st == 200, u
        st, body = _get(f"{b}/api/status")
        assert st == 200 and json.loads(body)["jobs"] == []
        st, body = _get(f"{b}/")
        assert st == 200 and b"BAUSCIA monitor" in body and b'href="/guide"' in body
        st, body = _get(f"{b}/guide")
        assert st == 200 and b"<h2>" in body and b"Add selected to cache" in body, body[:200]
        st, body = _get(f"{b}/api/days")
        u = json.loads(body)["usage"]
        assert st == 200 and u["max_bytes"] > 0 and u["bytes"] >= 0, body
        st, body = _get(f"{b}/api/job/cache?files=191226.gw")                       # Add to cache: not asked yet
        assert st == 200 and json.loads(body) == {"state": "none"}, body
        st, body = _get(f"{b}/api/job/cache?files=211226.gw", "POST")               # not a closed file
        assert st == 400, body
        loop.call_soon_threadsafe(loop.stop)


if __name__ == "__main__":
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        t0 = time.time()
        fn()
        print(f"{name}: passed ({time.time() - t0:.1f} s)")
