"""
Interfaccia web: oscilloscopio TBS2104B (CH1-3 uscite SQUID, CH4 generatore)
+ controllo elettronica Magnicon XXF-1.

Avvio (dalla cartella squid_control):
    python webui/server.py [--port 8765] [--serial /dev/magnicon] [--data-dir DIR]
poi aprire http://localhost:8765 (da remoto: tunnel ssh -L 8765:localhost:8765 o
port forwarding di VS Code). Il server ascolta solo su 127.0.0.1.

Le scritture verso l'elettronica sono rifiutate se l'interfaccia non e' "armata".
Ogni scrittura viene registrata in DIR/actions.log; i salvataggi vanno in DIR/*.h5
(default DIR = squid_control/data, esclusa da git).
"""
import argparse
import asyncio
import json
import signal
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

import numpy as np
import tornado.ioloop
import tornado.web
import tornado.websocket

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from squidctl import xxf1  # noqa: E402
from squidctl.scope import DEFAULT_RESOURCE, Scope  # noqa: E402
from squidctl import vphi  # noqa: E402

DATA = ROOT / "data"   # sovrascritto da --data-dir
MAX_PTS = 5000


def log_action(msg):
    with open(DATA / "actions.log", "a") as f:
        f.write(f"{datetime.now().isoformat(timespec='seconds')} {msg}\n")


def log_scope(msg):
    """Errori e riconnessioni dell'oscilloscopio (per capire quando e perche' si perde)."""
    with open(DATA / "scope.log", "a") as f:
        f.write(f"{datetime.now().isoformat(timespec='seconds')} {msg}\n")


class App:
    def __init__(self, args):
        self.args = args
        self.loop = None
        self.clients = set()
        self.scope = None
        self.scope_err = None
        self.elec = None
        self.elec_err = None
        self.running = True
        self.armed = False
        # ÷2 attivo: uscita Magnicon con 50 ohm in serie, segnale HF letto su 50 ohm -> le tracce
        # sono riferite al carico adattato (meta' della tensione a vuoto misurata a 1 Mohm)
        self.corr50 = True
        self.last = None          # ultimo record completo (per il salvataggio)
        self.status = {}          # ultimo stato elettronica per canale
        self.status_period = 2.0
        self.vphi_hw = 0.035      # semiampiezza della finestra del fit di VPhi [Phi0]
        self.last_vphi = None     # analisi V-Phi dell'ultimo record (salvata nell'h5)
        self.connect_scope()
        self.connect_elec()

    # -------------------------------------------------------- connessioni
    def connect_scope(self):
        old, self.scope = self.scope, None
        if old:
            try:
                old.close()   # attende la fine dell'acquisizione in corso
            except Exception:  # noqa: BLE001
                pass
        try:
            self.scope = Scope(self.args.scope)
            if self.scope_err:
                log_scope(f"riconnesso: {self.scope.idn}")
            self.scope_err = None
        except Exception as e:  # noqa: BLE001
            if repr(e) != self.scope_err:
                log_scope(f"connessione fallita: {e!r}")
            self.scope, self.scope_err = None, repr(e)

    def scope_error(self, sc, e):
        """Errore durante l'uso dello scope: device clear e, se non basta, nuova connessione.
        Senza clear la risposta pendente sfaserebbe tutte le query successive."""
        log_scope(f"errore: {e!r}")
        try:
            sc.recover()
            log_scope("recuperato con device clear")
        except Exception as e2:  # noqa: BLE001
            log_scope(f"clear fallito ({e2!r}): nuova connessione")
            if self.scope is sc:
                self.connect_scope()
                self.push(self.info())

    def need_scope(self):
        if self.scope is None:
            raise IOError(f"oscilloscopio non connesso ({self.scope_err})")
        return self.scope

    def connect_elec(self):
        try:
            if self.elec:
                self.elec.close()
            self.elec = xxf1.XXF1(self.args.serial)
            self.elec_err = None
            self.ident = {c: self.elec.ident(c) for c in xxf1.XXF1.CHANNELS}
        except Exception as e:  # noqa: BLE001
            self.elec, self.elec_err = None, repr(e)

    # ---------------------------------------------------------- broadcast
    def send(self, msg: dict):
        s = json.dumps(msg)
        for c in list(self.clients):
            try:
                c.write_message(s)
            except Exception:  # noqa: BLE001
                self.clients.discard(c)

    def push(self, msg: dict):
        """Da thread: inoltra al loop di tornado."""
        if self.loop:
            self.loop.add_callback(self.send, msg)

    def info(self):
        return {"type": "info", "scope": self.scope.idn if self.scope else None,
                "scope_err": self.scope_err,
                "elec": self.elec.port_name if self.elec else None, "elec_err": self.elec_err,
                "ident": getattr(self, "ident", None) if self.elec else None,
                "running": self.running, "armed": self.armed, "corr50": self.corr50,
                "vphi_hw": self.vphi_hw}

    # ------------------------------------------------------------- thread
    def scope_thread(self):
        t_retry = 0.0
        while True:
            if self.scope is None and time.monotonic() - t_retry > 5:
                t_retry = time.monotonic()   # riconnessione automatica ogni 5 s
                self.connect_scope()
                self.push(self.info())
            sc = self.scope
            if not (self.running and sc):
                time.sleep(0.2)
                continue
            try:
                r = sc.acquire(force_after=1.0, correction_50ohm=self.corr50)
                self.last = r
                n = len(r["t"])
                step = max(1, int(np.ceil(n / MAX_PTS)))
                msg = {"type": "wave", "t": np.round(r["t"][::step], 9).tolist(), "meta": r["meta"]}
                for c in range(1, 5):
                    v = r[f"CH{c}"]
                    msg[f"CH{c}"] = np.round(v[::step], 6).tolist()
                    msg["meta"][f"CH{c}_stats"] = {"mean": float(v.mean()), "std": float(v.std()),
                                                   "vpp": float(np.ptp(v))}
                msg["step"] = step
                vp = self.analyze_vphi(r)
                self.last_vphi = vp
                if vp:
                    msg["vphi"] = vp
                self.push(msg)
            except Exception as e:  # noqa: BLE001
                self.push({"type": "error", "src": "scope", "msg": repr(e)})
                if self.scope is sc:
                    self.scope_error(sc, e)
                time.sleep(1.0)

    def analyze_vphi(self, r):
        """V-Phi del canale con il monitor acceso (uno solo), sul record r.
        L'analisi usa la tensione a vuoto (traccia x2 se il ÷2 e' attivo) e riporta anche
        VPhi su 50 ohm (uscita Magnicon con 50 ohm in serie: meta' della tensione a vuoto)."""
        mon = [c for c, st in sorted(self.status.items()) if st["params"]["gen_monitor_on"]]
        if not mon:
            return None
        if len(mon) > 1:
            return {"error": f"monitor acceso su piu' canali ({mon}): CH4 non e' una rampa"}
        c = mon[0]
        p = self.status[c]["params"]
        g1 = p["gen1"]
        if not p["gen1_on"] or g1["source"] != "Phib" or g1["wave"] != "triangle":
            return {"ch": c, "error": "serve il generatore 1 acceso, triangolare, su Phib"}
        k = 2.0 if self.corr50 else 1.0
        try:
            a = vphi.analyze(r["t"], r[f"CH{c}"] * k, r["CH4"] * k, pp_uA=g1["amp_pp"],
                             halfwidth=self.vphi_hw)
        except ValueError as e:
            return {"ch": c, "error": str(e)}
        a.update(ch=c, halfwidth=self.vphi_hw, disp_factor=1.0 / k, pp_uA=g1["amp_pp"],
                 VPhi_50ohm=a["VPhi_V_per_Phi0"] / 2, VPhi_50ohm_err=a["VPhi_err"] / 2,
                 Ib_uA=p["Ib_uA"], Vb_uV=p["Vb_uV"], Phib_uA=p["Phib_uA"],
                 navg=r["meta"].get("navg", 1), t_acq=r["meta"]["t_acq"])
        return a

    def elec_thread(self):
        while True:
            time.sleep(self.status_period)
            if not self.elec:
                continue
            for c in xxf1.XXF1.CHANNELS:
                try:
                    st = self.elec.status(c)
                    self.status[c] = st
                    self.push({"type": "status", **st})
                except Exception as e:  # noqa: BLE001
                    self.push({"type": "error", "src": f"elec ch{c}", "msg": repr(e)})

    # ----------------------------------------------------------- comandi
    def handle(self, m: dict):
        """Eseguito in un thread dell'executor. Ritorna il testo della risposta."""
        cmd = m.get("cmd")
        if cmd == "info":
            return self.info()
        if cmd == "run":
            self.running = bool(m["on"])
            if not self.running and self.scope:
                self.scope.run()
            return self.info()
        if cmd == "vphi_cfg":
            hw = float(m["halfwidth"])
            if not 0.005 <= hw <= 0.25:
                raise ValueError("finestra fuori da [0.005, 0.25] Phi0")
            self.vphi_hw = hw
            return {"type": "ok", "msg": f"finestra fit VPhi = +-{hw} Phi0"}
        if cmd == "corr50":
            self.corr50 = bool(m["on"])
            return self.info()
        if cmd == "arm":
            self.armed = bool(m["on"])
            log_action(f"ARMED={self.armed}")
            return self.info()
        if cmd == "reconnect":
            if m.get("what") == "scope":
                self.connect_scope()
            else:
                self.connect_elec()
            return self.info()
        if cmd in ("scope_settings", "scope_set"):
            sc = self.need_scope()
            try:
                if cmd == "scope_set":
                    kind = m["kind"]
                    if kind == "channel":
                        sc.set_channel(int(m["ch"]), **m["values"])
                    elif kind == "horizontal":
                        sc.set_horizontal(**m["values"])
                    elif kind == "trigger":
                        sc.set_trigger(**m["values"])
                    elif kind == "average":
                        sc.set_averaging(int(m["n"]))
                    elif kind == "autoscale":
                        r = sc.acquire(force_after=1.0, correction_50ohm=False)
                        for c in m.get("chs", [1, 2, 3, 4]):
                            sc.autoscale_channel(int(c), r[f"CH{c}"])
                return {"type": "scope_settings", **sc.settings()}
            except Exception as e:  # noqa: BLE001
                if not isinstance(e, ValueError):
                    self.scope_error(sc, e)
                raise
        if cmd == "save":
            return self.save(m.get("name", ""), m.get("note", ""))
        if cmd == "status":
            st = self.elec.status(int(m["ch"]))
            self.status[int(m["ch"])] = st
            self.push({"type": "status", **st})
            return {"type": "ok", "msg": f"ch{m['ch']} letto"}

        # ---- da qui in poi: comandi verso l'elettronica
        if not self.elec:
            raise RuntimeError("elettronica non connessa")
        ch = int(m["ch"])
        if cmd == "raw":
            letter, sub, data = m["letter"], int(m["sub"], 16), m.get("data", "")
            if sub & 8:
                return {"type": "ok", "msg": f"ch{ch} {letter}{sub:X} -> {self.elec.read(ch, letter, sub & 7)}"}
            self._require_armed()
            log_action(f"ch{ch} RAW {letter}{sub:X}{data}")
            self.elec.write_raw(ch, letter, sub, data)
            return {"type": "ok", "msg": f"ch{ch} {letter}{sub:X}{data} -> |0"}
        if cmd == "set":
            self._require_armed()
            p, v = m["param"], m["value"]
            before = self.elec.dump(ch)
            fn = {"Ib": lambda: self.elec.set_Ib(ch, float(v)),
                  "Vb": lambda: self.elec.set_Vb(ch, float(v)),
                  "Phib": lambda: self.elec.set_Phib(ch, float(v)),
                  "mode": lambda: self.elec.set_mode(ch, str(v)),
                  "PhiX": lambda: self.elec.set_PhiX(ch, float(v)),
                  "I": lambda: self.elec.set_I(ch, float(v["uA"]), v.get("range")),
                  "switches": lambda: self.elec.set_switches(ch, **v),
                  "PhiX_disconnect": lambda: self.elec.set_PhiX_disconnect(ch, bool(v)),
                  "mode_cfg": lambda: self.elec.set_mode_cfg(ch, **v),
                  "gen": lambda: self.elec.set_generator(ch, **v),
                  "gen_enable": lambda: self.elec.gen_enable(ch, **v)}[p]
            log_action(f"ch{ch} SET {p}={v!r} | prima: {before}")
            after = fn()
            if not isinstance(after, str):      # es. set_mode_cfg: elenco dei registri scritti
                after = f"{after} {self.elec.dump(ch)}"
            log_action(f"ch{ch}   dopo: {after}")
            msg = f"ch{ch} {p} = {v} (verificato sul dump)"
            if p == "gen_enable" and v.get("monitor"):
                # l'uscita MON/BRC e' unica: monitor attivo su un solo canale alla volta
                for c in xxf1.XXF1.CHANNELS:
                    if c == ch:
                        continue
                    v4 = int(xxf1.split_dump(self.elec.dump(c))["v4"], 16)
                    if v4 & 4:
                        d = self.elec.write_field(c, "v4", f"{v4 & ~4:X}")
                        log_action(f"ch{c} monitor OFF (monitor attivato su ch{ch}) | dopo: {d}")
                        msg += f"; monitor spento su ch{c}"
                        self.push({"type": "status", **self.elec.status(c)})
                # rampa del monitor: +-0.5 V -> trigger stabile su CH4, fronte di salita, 0 V
                if self.scope:
                    self.scope.set_trigger(source="CH4", level=0.0, slope="RISe")
                    msg += "; trigger oscilloscopio su CH4 0 V salita"
            st = self.elec.status(ch)
            self.status[ch] = st   # stato aggiornato subito (usato dal salvataggio)
            self.push({"type": "status", **st})
            return {"type": "ok", "msg": msg}
        raise ValueError(f"comando sconosciuto {cmd}")

    def _require_armed(self):
        if not self.armed:
            raise PermissionError("scritture disabilitate: armare l'interfaccia")

    def save(self, name, note):
        import h5py
        r = self.last
        if r is None:
            raise RuntimeError("nessun record da salvare")
        ts = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        fn = DATA / (name if name.endswith(".h5") else (name or "snapshots") + ".h5")
        with h5py.File(fn, "a") as f:
            g = f.create_group(ts)
            g.create_dataset("Time", data=r["t"])
            for c in range(1, 5):
                g.create_dataset(f"CH{c}", data=r[f"CH{c}"])
            g.attrs["note"] = note
            if self.last_vphi:
                g.attrs["vphi"] = json.dumps(self.last_vphi)
            g.attrs["correction_50ohm"] = self.corr50
            g.attrs["scope_meta"] = json.dumps(r["meta"])
            try:
                g.attrs["scope_settings"] = json.dumps(self.scope.settings())
            except Exception:  # noqa: BLE001
                pass
            for c, st in self.status.items():
                g.attrs[f"elec_ch{c}_dump"] = st["dump"]
                g.attrs[f"elec_ch{c}_params"] = json.dumps(st["params"])
        return {"type": "ok", "msg": f"salvato {fn}:{ts}"}


class WS(tornado.websocket.WebSocketHandler):
    def initialize(self, app):
        self.app = app

    def open(self):
        self.app.clients.add(self)
        self.write_message(json.dumps(self.app.info()))
        for st in self.app.status.values():
            self.write_message(json.dumps({"type": "status", **st}))

    def on_close(self):
        self.app.clients.discard(self)

    async def on_message(self, message):
        m = json.loads(message)
        rid = m.get("id")
        try:
            res = await asyncio.get_running_loop().run_in_executor(None, self.app.handle, m)
            res = {**res, "id": rid, "ok": True}
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            res = {"type": "reply", "id": rid, "ok": False, "msg": f"{type(e).__name__}: {e}"}
        if res.get("type") == "info":
            self.app.send(res)
        try:
            self.write_message(json.dumps(res))
        except tornado.websocket.WebSocketClosedError:
            pass


def main():
    global DATA
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--serial", default=None, help="porta seriale (default: ricerca per VID/PID)")
    ap.add_argument("--scope", default=DEFAULT_RESOURCE)
    ap.add_argument("--data-dir", default=str(DATA), help="cartella per actions.log e file .h5")
    args = ap.parse_args()
    DATA = Path(args.data_dir).expanduser().resolve()
    DATA.mkdir(parents=True, exist_ok=True)

    app = App(args)
    print(app.info())
    static = Path(__file__).parent / "static"
    web = tornado.web.Application([
        (r"/ws", WS, {"app": app}),
        (r"/(.*)", tornado.web.StaticFileHandler, {"path": static, "default_filename": "index.html"}),
    ])
    web.listen(args.port, address="127.0.0.1")
    app.loop = tornado.ioloop.IOLoop.current()
    threading.Thread(target=app.scope_thread, daemon=True).start()
    threading.Thread(target=app.elec_thread, daemon=True).start()
    print(f"http://localhost:{args.port}")
    # SIGTERM/SIGINT: ferma il loop e rimette l'oscilloscopio in acquisizione continua
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *a: app.loop.add_callback_from_signal(app.loop.stop))
    try:
        app.loop.start()
    finally:
        # niente nuove acquisizioni; close() attende quella in corso (nessuna risposta pendente)
        app.running = False
        if app.scope:
            app.scope.close()


if __name__ == "__main__":
    main()
