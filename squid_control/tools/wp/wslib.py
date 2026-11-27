"""
Funzioni comuni agli script di tools/wp: client del server web (websocket) e stima robusta
della pendenza della curva V-Phi.

Gli script parlano con webui/server.py, che deve essere attivo (./webui.sh start): il server
resta l'unico programma che usa seriale e oscilloscopio. Le scritture passano dal server, sono
verificate sul dump e registrate in data/actions.log come quelle fatte dalla pagina.

Indirizzo del server: variabile d'ambiente SQUID_WS (default ws://127.0.0.1:8765/ws).
"""
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import websocket

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from squidctl import vphi  # noqa: E402

DATA = ROOT / "data"
URL = os.environ.get("SQUID_WS", "ws://127.0.0.1:8765/ws")
V4_POS = 108   # posizione nel dump z8 della cifra di accensione dei generatori (bit0 G1, bit1 G2, bit2 monitor)


class Client:
    def __init__(self, url=URL):
        self.ws = websocket.create_connection(url, timeout=60)
        self.nid = 9000
        self.pending = []

    def cmd(self, o):
        self.nid += 1
        o["id"] = self.nid
        self.ws.send(json.dumps(o))
        while True:
            r = json.loads(self.ws.recv())
            if r.get("id") == self.nid:
                if not r.get("ok", True):
                    raise RuntimeError(r.get("msg", r))
                return r
            self.pending.append(r)

    def nxt(self, pred, timeout=40):
        t0 = time.time()
        while time.time() - t0 < timeout:
            while self.pending:
                r = self.pending.pop(0)
                if pred(r):
                    return r
            r = json.loads(self.ws.recv())
            if pred(r):
                return r
        raise TimeoutError("nessun messaggio atteso dal server")

    def info(self):
        return self.cmd({"cmd": "info"})

    def status(self, ch):
        self.pending.clear()
        self.cmd({"cmd": "status", "ch": ch})
        return self.nxt(lambda r: r.get("type") == "status" and r.get("channel") == ch)

    def set(self, ch, par, v):
        """Parametri: Ib [uA], Vb [uV], Phib [uA], I [uA], gen_enable {g1,g2,monitor}, ..."""
        if par == "I":
            v = {"uA": v}
        r = self.cmd({"cmd": "set", "ch": ch, "param": par, "value": v})["msg"]
        if "verificato" not in r:
            print("  ", r[:150], flush=True)

    def set_v4(self, ch, digit):
        """Riscrive esattamente la cifra v4 (generatori e monitor) presa da un dump salvato."""
        self.cmd({"cmd": "raw", "ch": ch, "letter": "v", "sub": "4", "data": digit})

    def frames(self, n, skip=2):
        """n record nuovi dal server (i primi skip scartati: possono precedere l'ultima scrittura)."""
        self.pending.clear()
        for _ in range(skip):
            self.nxt(lambda r: r.get("type") == "wave")
        return [self.nxt(lambda r: r.get("type") == "wave") for _ in range(n)]


class Session:
    """Arma le scritture e avvia l'acquisizione; all'uscita rimette armamento e acquisizione
    com'erano. Uso: with Session(cl): ..."""

    def __init__(self, cl, mode="vphi"):
        self.cl, self.mode = cl, mode

    def __enter__(self):
        i = self.cl.info()
        self.armed0, self.run0, self.mode0 = i["armed"], i["running"], i.get("mode", "vphi")
        if i.get("mode", "vphi") != self.mode:
            self.cl.cmd({"cmd": "noise_cfg", "on": self.mode == "noise"})
        self.cl.cmd({"cmd": "arm", "on": True})
        self.cl.cmd({"cmd": "run", "on": True})
        return self

    def __exit__(self, *a):
        self.cl.cmd({"cmd": "run", "on": self.run0})
        if self.mode0 != self.mode:
            self.cl.cmd({"cmd": "noise_cfg", "on": self.mode0 == "noise"})
        self.cl.cmd({"cmd": "arm", "on": self.armed0})
        return False


def local_slopes(t, v, ramp, pp_uA, hw=0.035):
    """V a vuoto [V]. Pendenza massima in salita e in discesa entro +-0.5 Phi0 dal WP (fit
    lineare su +-hw Phi0 attorno a ogni punto), con posizione [Phi0] e V nel punto;
    VPhi e V al WP; periodo in uA di Phib; picco-picco della curva."""
    a = vphi.analyze(t, v, ramp, pp_uA=pp_uA, halfwidth=hw)
    i0, i1 = a["seg"]
    ph = ((t - a["t_wp"]) * a["phi_per_s"])[i0:i1]
    vv = v[i0:i1]
    sel = np.where(np.abs(ph) <= 0.5)[0]
    best = {+1: None, -1: None}
    for j in sel[::2]:
        w = np.abs(ph - ph[j]) <= hw
        if w.sum() < 8:
            continue
        k, q = np.polyfit(ph[w], vv[w], 1)
        for s in (+1, -1):
            if best[s] is None or s * k > best[s][0]:
                best[s] = (s * k, float(ph[j]), float(k * ph[j] + q))
    return {"up": best[+1][0], "up_at": best[+1][1], "up_V": best[+1][2],
            "dn": best[-1][0], "dn_at": best[-1][1], "dn_V": best[-1][2],
            "VPhi": a["VPhi_V_per_Phi0"], "Vwp": a["V_wp"], "T": a["period_uA"],
            "pp": float(np.ptp(vphi._smooth(vv, 15)[sel]))}


def measure(cl, ch, pp_uA, n=None):
    """Media di local_slopes su n record (default: variabile NFR o 3). Tensioni a vuoto:
    il server invia le tracce divise per 2 (÷2 attivo), qui si rimoltiplica."""
    n = n or int(os.environ.get("NFR", 3))
    k = 2.0 if cl.info()["corr50"] else 1.0
    rs = []
    for m in cl.frames(n):
        t, v, r = np.array(m["t"]), np.array(m[f"CH{ch}"]) * k, np.array(m["CH4"]) * k
        try:
            rs.append(local_slopes(t, v, r, pp_uA))
        except ValueError:
            pass
    if not rs:
        return None
    out = {key: float(np.mean([x[key] for x in rs])) for key in rs[0]}
    out.update(n=len(rs), up_sd=float(np.std([x["up"] for x in rs])))
    return out


def require_vphi_setup(p, ch):
    """Generatore 1 acceso, triangolare, su Phib, monitor acceso sul canale."""
    g = p["gen1"]
    if not (p["gen1_on"] and g["source"] == "Phib" and g["wave"] == "triangle" and p["gen_monitor_on"]):
        raise SystemExit(f"ch{ch}: serve il generatore 1 acceso, triangolare, su Phib, con il monitor "
                         f"acceso su questo canale (pagina: Generatore 1 -> G1 on + monitor)")
