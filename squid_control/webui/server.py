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
from squidctl import noise  # noqa: E402

DATA = ROOT / "data"   # sovrascritto da --data-dir
MAX_PTS = 5000


def log_action(msg):
    with open(DATA / "actions.log", "a") as f:
        f.write(f"{datetime.now().isoformat(timespec='seconds')} {msg}\n")


def log_scope(msg):
    """Errori e riconnessioni dell'oscilloscopio (per capire quando e perche' si perde)."""
    with open(DATA / "scope.log", "a") as f:
        f.write(f"{datetime.now().isoformat(timespec='seconds')} {msg}\n")


# campi del dump che definiscono il punto di lavoro (bias, modo, amplificatore, sorgenti)
WP_FIELDS = ("a", "b", "c", "f", "j", "m", "n0", "n1", "q", "r", "S", "Q", "O")


def wp_key(dump):
    d = xxf1.split_dump(dump)
    return "".join(d[k] for k in WP_FIELDS)


def noise_key(dump, scale):
    """Configurazione che rende confrontabili due record di rumore: punto di lavoro,
    generatori (accesi/spenti e forma) e scala dell'oscilloscopio."""
    d = xxf1.split_dump(dump)
    return wp_key(dump) + d["v1"] + d["v4"] + f"|{scale:g}"


def load_vphi_cal():
    """VPhi iniziale per canale dall'ultimo data/squid_state_*.json (poi aggiornato dai fit)."""
    cal = {}
    files = sorted(DATA.glob("squid_state_*.json"))
    if not files:
        return cal
    try:
        d = json.loads(files[-1].read_text())
        for c, ch in d["channels"].items():
            s = ch.get("sensitivity")
            if s:
                # VPhi di linea (carico 50 ohm); i file fino al 2026-12-04 lo chiamano VPhi_50ohm
                v = s.get("VPhi_V_per_Phi0") or s["VPhi_50ohm_V_per_Phi0"]
                cal[int(c)] = {"VPhi": v[0], "err": v[1],
                               "t": datetime.fromisoformat(d["created"]).timestamp(),
                               "source": files[-1].name, "wp": wp_key(ch["dump"])}
    except Exception as e:  # noqa: BLE001
        print(f"VPhi da {files[-1]} non letto: {e!r}")
    return cal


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
        # Tutte le tensioni (tracce, VPhi, rumore) sono quelle sul carico da 50 ohm della linea verso la
        # RFSoC. Il ÷2 non si imposta a mano: lo decide corr50 dal modo e dalla presenza del tee.
        self.tee = not getattr(args, "senza_tee", False)
        self.last = None          # ultimo record completo (per il salvataggio)
        self.status = {}          # ultimo stato elettronica per canale
        self.status_period = 2.0
        self.vphi_hw = 0.035      # semiampiezza della finestra del fit di VPhi [Phi0]
        self.last_vphi = None     # analisi V-Phi dell'ultimo record (salvata nell'h5)
        # modo dell'oscilloscopio: "vphi" (record brevi, generatore e monitor) o "noise" (PSD)
        self.mode = "vphi"
        self.noise_nwin = 20      # finestre LF di Welch richieste (2 per record)
        self.noise_buf = None     # buffer su disco, creato al primo record di rumore
        self.noise_scale = {c: 0.02 for c in noise.CHANNELS}   # V/div in modo rumore
        self.noise_saved = None   # impostazioni dello scope da ripristinare all'uscita
        self.noise_t_rec = None   # durata dell'ultimo ciclo acquisizione + lettura [s]
        self.vphi_cal = load_vphi_cal()   # VPhi per canale per la conversione in flusso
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

    @property
    def corr50(self):
        """÷2 sulla lettura dell'oscilloscopio (1 Mohm) per avere la tensione di linea (carico 50 ohm).
        Uscita Magnicon con 50 ohm in serie: su un carico da 50 ohm la linea ha meta' della tensione a vuoto.
        - Modo V-Phi: sempre acceso. La rampa e' a ~100 Hz, dove la RFSoC (accoppiata in AC) non carica
          la linea neanche con il tee: l'oscilloscopio legge la tensione a vuoto.
        - Modo rumore: spento con il tee (ai MHz la RFSoC e' circa 50 ohm in parallelo e il tee legge gia'
          la tensione di linea), acceso senza tee (oscilloscopio da solo, lettura a vuoto)."""
        return self.mode == "vphi" or not self.tee

    def info(self):
        return {"type": "info", "scope": self.scope.idn if self.scope else None,
                "scope_err": self.scope_err,
                "elec": self.elec.port_name if self.elec else None, "elec_err": self.elec_err,
                "ident": getattr(self, "ident", None) if self.elec else None,
                "running": self.running, "armed": self.armed, "corr50": self.corr50, "tee": self.tee,
                "vphi_hw": self.vphi_hw, "mode": self.mode, "noise_nwin": self.noise_nwin}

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
                if self.mode == "noise":
                    if self.noise_saved is None:
                        self.noise_enter(sc)
                    self.noise_step(sc)
                    continue
                if self.noise_saved is not None:
                    self.noise_exit(sc)
                r = sc.acquire(force_after=1.0, correction_50ohm=self.corr50)
                if self.mode != "vphi":
                    continue   # modo cambiato durante l'acquisizione: record non pubblicato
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
        L'analisi usa le tracce come sono mostrate, cioe' la tensione di linea (carico 50 ohm)."""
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
        try:
            a = vphi.analyze(r["t"], r[f"CH{c}"], r["CH4"], pp_uA=g1["amp_pp"], halfwidth=self.vphi_hw)
        except ValueError as e:
            return {"ch": c, "error": str(e)}
        self.vphi_cal[c] = {"VPhi": a["VPhi_V_per_Phi0"], "err": a["VPhi_err"], "t": time.time(),
                            "source": "fit dal vivo", "wp": wp_key(self.status[c]["dump"])}
        a.update(ch=c, halfwidth=self.vphi_hw, disp_factor=1.0, pp_uA=g1["amp_pp"],
                 Ib_uA=p["Ib_uA"], Vb_uV=p["Vb_uV"], Phib_uA=p["Phib_uA"],
                 navg=r["meta"].get("navg", 1), t_acq=r["meta"]["t_acq"])
        return a

    # ------------------------------------------------------ modo rumore
    def noise_enter(self, sc):
        """Salva le impostazioni dello scope e passa a 200 000 punti a 125 MS/s, AC, SAMPLE."""
        self.noise_saved = sc.settings()
        sc.set_averaging(1)
        sc.set_horizontal(record=noise.REC, scale=noise.HSCALE)
        sc.set_trigger(mode="AUTO")
        for c in noise.CHANNELS:
            sc.set_channel(c, coupling="AC", scale=self.noise_scale[c], offset=0.0, position=0.0)
        self.push({"type": "ok", "msg": "oscilloscopio in modo rumore: 200 000 punti, 125 MS/s, CH1-3 in AC"})

    def noise_exit(self, sc):
        """Ripristina le impostazioni dello scope salvate all'ingresso nel modo rumore."""
        s0, self.noise_saved = self.noise_saved, None
        for c in noise.CHANNELS:
            x = s0["channels"][c]
            sc.set_channel(c, coupling=x["coupling"], scale=x["scale"], offset=x["offset"],
                           position=x["position"])
        sc.set_horizontal(record=s0["record"], scale=s0["hscale"])
        sc.set_trigger(mode=s0["trig_mode"])
        sc.set_averaging(s0["navg"])
        self.push({"type": "ok", "msg": "oscilloscopio riportato alle impostazioni V-Phi"})
        self.push({"type": "scope_settings", **sc.settings()})

    def noise_step(self, sc):
        """Un record di CH1-3: buffer su disco, PSD media per canale, scala automatica."""
        t0 = time.monotonic()
        r = sc.acquire(channels=noise.CHANNELS, force_after=0.3, width=1, keep_raw=True, timeout=60)
        fs = 1.0 / (r["t"][1] - r["t"][0])
        if len(r["t"]) != noise.REC or abs(fs / noise.FS_EXPECTED - 1) > 1e-3:
            # impostazioni cambiate dal pannello dell'oscilloscopio: record scartato, le riapplico
            sc.set_horizontal(record=noise.REC, scale=noise.HSCALE)
            self.push({"type": "error", "src": "rumore",
                       "msg": f"record di {len(r['t'])} punti a {fs:.3g} S/s scartato: base tempi reimpostata"})
            return
        n_rec = -(-self.noise_nwin // noise.windows_per_record())
        if self.noise_buf is None:
            self.noise_buf = noise.NoiseBuffer(DATA / "noise_buffer", n_rec)
        self.noise_buf.resize(n_rec)
        codes, scaling, keys, valid, chinfo = {}, {}, {}, {}, {}
        lf = 0.5 if self.corr50 else 1.0   # lettura dell'oscilloscopio -> tensione di linea
        for c in noise.CHANNELS:
            v = r[f"CH{c}"]
            std, clip, scale = float(np.std(v)), r["meta"][f"CH{c}_clip"], self.noise_scale[c]
            codes[c] = r["raw"][c][0]
            scaling[c] = r["raw"][c][1:]
            st = self.status.get(c)
            keys[c] = noise_key(st["dump"], scale) if st else f"?|{scale:g}"
            valid[c] = not clip
            chinfo[c] = {"std": std * lf, "clip": clip, "scale": scale,
                         "gen_on": bool(st and (st["params"]["gen1_on"] or st["params"]["gen2_on"]))}
            new = noise.scale_for(std, scale, clip)
            if new != scale:
                sc.set_channel(c, scale=new)
                self.noise_scale[c] = new
                chinfo[c]["rescaled"] = new
        self.noise_buf.add(codes, scaling, fs, keys, valid)
        self.noise_t_rec = time.monotonic() - t0
        f = self.noise_buf.f
        msg = {"type": "noise", "f": [float(f"{x:.6g}") for x in f], "fs": fs, "t": time.time(),
               "nwin": self.noise_nwin, "n_rec_target": n_rec,
               "win_per_rec": [noise.windows_per_record(), noise.windows_per_record(nps=noise.NPS_HF)],
               "nperseg": [noise.NPS_LF, noise.NPS_HF], "f_split": noise.F_SPLIT,
               "t_rec": self.noise_t_rec, "corr50": self.corr50, "ch": {}}
        for c in noise.CHANNELS:
            P, k = self.noise_buf.average(c, keys[c])
            cal = self.vphi_cal.get(c)
            vp = None
            if cal:
                vp = {k2: cal[k2] for k2 in ("VPhi", "err", "t", "source")}
                vp["wp_match"] = bool(self.status.get(c)) and cal["wp"] == wp_key(self.status[c]["dump"])
            msg["ch"][str(c)] = {**chinfo[c], "n_rec": k, "vphi": vp,
                                 "psd": None if P is None else [float(f"{x * lf * lf:.4g}") for x in P]}
        self.push(msg)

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
        if cmd == "noise_cfg":
            if "nwin" in m:
                n = int(m["nwin"])
                if not 2 <= n <= 1000:
                    raise ValueError("finestre fra 2 e 1000")
                self.noise_nwin = n
            if "on" in m:
                self.mode = "noise" if m["on"] else "vphi"
            return self.info()
        if cmd == "tee":
            self.tee = bool(m["on"])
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
            g.attrs["tee"] = self.tee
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
    ap.add_argument("--senza-tee", action="store_true",
                    help="oscilloscopio da solo sull'uscita SQUID, senza tee verso la RFSoC: ÷2 acceso anche in modo rumore")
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
            if app.noise_saved is not None:
                try:
                    time.sleep(0.5)
                    with app.scope.lock:   # attende l'acquisizione in corso
                        pass
                    app.noise_exit(app.scope)
                except Exception as e:  # noqa: BLE001
                    print(f"ripristino dello scope dopo il modo rumore non riuscito: {e!r}")
            app.scope.close()


if __name__ == "__main__":
    main()
