"""
Tektronix TBS2104B (4 canali) via socket LAN, derivato da
BAWSHA/src/instruments/TBS2000B.py (che legge solo CH1/CH2; non modificato).

Differenze rispetto all'originale:
- legge CH1..CH4;
- trasferimento binario a 1 byte (RIBinary) invece di ASCII;
- acquisizione a sequenza singola (STOPAfter SEQuence): i canali vengono
  dallo stesso record e ogni chiamata restituisce un record nuovo.
  STATE OFF/RUN come in capture_screen() rileggeva lo stesso record se
  chiamato in rapida successione.

Assegnazione: CH1..CH3 = uscite SQUID 1..3, CH4 = monitor del generatore.

Connessione: VXI-11 (TCPIP::...::INSTR) e non il socket grezzo sulla porta 4000.
Sul socket, se il client si chiude con risposte non ancora lette (programma interrotto
a meta' di una query o di un CURVe?), il TBS smette di rispondere a tutti i comandi e si
sblocca solo riavviandolo (riprodotto il 27/11/2026). Su VXI-11 lo stesso abbandono lascia
lo strumento in attesa, ma un device clear lo ripristina: per questo la connessione
comincia sempre con un clear. Costo: ~95 ms invece di ~57 ms per CURVe? da 2000 punti.
"""
import threading
import time

import numpy as np
import pyvisa

DEFAULT_RESOURCE = "TCPIP::100.100.100.3::INSTR"


class Scope:
    def __init__(self, resource: str = DEFAULT_RESOURCE, timeout_ms: int = 10000):
        rm = pyvisa.ResourceManager("@py")
        self.instr = rm.open_resource(resource)
        self.instr.read_termination = "\n"
        self.instr.write_termination = "\n"
        self.lock = threading.Lock()
        try:
            self._clear()
            self.instr.timeout = timeout_ms
            self.idn = self.instr.query("*IDN?").strip()
            if not self.idn.startswith("TEKTRONIX"):
                raise IOError(f"risposta inattesa a *IDN?: {self.idn[:60]!r}")
            mode = self.instr.query("ACQuire:MODe?").strip().upper()
            self.navg = int(self.instr.query("ACQuire:NUMAVg?")) if mode.startswith("AVE") else 1
        except Exception:
            self.instr.close()   # non lasciare link aperti a ogni tentativo di riconnessione
            raise

    def _clear(self):
        """Riporta lo strumento in uno stato pulito (risposte pendenti, parser in attesa).
        VXI-11: device clear. Socket: non esiste un clear, si svuota il buffer di lettura."""
        if self.instr.resource_name.upper().endswith("::INSTR"):
            self.instr.timeout = 5000
            self.instr.clear()
            # il TBS esegue il clear in modo asincrono: un comando inviato subito dopo
            # viene perso e la query va in timeout (verificato)
            time.sleep(0.5)
            return
        self.instr.timeout = 300
        for _ in range(200):
            try:
                self.instr.read_raw()
            except pyvisa.errors.VisaIOError:
                break

    def recover(self, timeout_ms: int = 10000):
        """Dopo un errore a meta' di una query: clear e verifica con *IDN?."""
        with self.lock:
            for attempt in range(2):
                self._clear()
                self.instr.timeout = 3000
                try:
                    idn = self.instr.query("*IDN?").strip()
                    break
                except pyvisa.errors.VisaIOError:
                    if attempt:
                        raise
            self.instr.timeout = timeout_ms
            if not idn.startswith("TEKTRONIX"):
                raise IOError(f"risposta inattesa a *IDN?: {idn[:60]!r}")

    AVG_CHOICES = (1, 2, 4, 8, 16, 32, 64, 128)

    def set_averaging(self, n: int):
        """n = 1: modo SAMPLE; n > 1: media hardware su n acquisizioni (richiede un trigger stabile)."""
        n = int(n)
        if n not in self.AVG_CHOICES:
            raise ValueError(f"numero di medie fra {self.AVG_CHOICES}")
        self.w("ACQuire:MODe SAMple" if n == 1 else f"ACQuire:MODe AVErage;:ACQuire:NUMAVg {n}")
        self.navg = n

    def close(self):
        # il lock attende la fine dell'acquisizione in corso: non si chiude mai con una
        # risposta pendente
        with self.lock:
            try:
                self.instr.write("ACQuire:STOPAfter RUNSTop;:ACQuire:STATE RUN;:DATa:ENCdg ASCii")
            finally:
                self.instr.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
        return False

    def q(self, cmd):
        with self.lock:
            return self.instr.query(cmd).strip()

    def w(self, cmd):
        with self.lock:
            self.instr.write(cmd)

    # ------------------------------------------------------------ settings
    def settings(self) -> dict:
        with self.lock:
            q = lambda c: self.instr.query(c).strip()  # noqa: E731
            ch = {}
            for c in range(1, 5):
                ch[c] = {
                    "on": q(f"SELect:CH{c}?") == "1",
                    "scale": float(q(f"CH{c}:SCAle?")),
                    "position": float(q(f"CH{c}:POSition?")),
                    "offset": float(q(f"CH{c}:OFFSet?")),
                    "probe_gain": float(q(f"CH{c}:PRObe:GAIN?")),
                    "coupling": q(f"CH{c}:COUPling?"),
                }
            return {
                "idn": self.idn,
                "channels": ch,
                "hscale": float(q("HORizontal:SCAle?")),
                "record": int(float(q("HORizontal:RECOrdlength?"))),
                "trig_source": q("TRIGger:A:EDGE:SOURce?"),
                "trig_level": float(q(f"TRIGger:A:LEVel:{q('TRIGger:A:EDGE:SOURce?')}?")),
                "trig_mode": q("TRIGger:A:MODe?"),
                "trig_slope": q("TRIGger:A:EDGE:SLOpe?"),
                "acq_mode": q("ACQuire:MODe?"),
                "navg": self.navg,
            }

    def set_channel(self, c: int, scale=None, position=None, offset=None, probe_gain=None,
                    coupling=None, on=None):
        cmds = []
        if on is not None:
            cmds.append(f"SELect:CH{c} {'ON' if on else 'OFF'}")
        if probe_gain is not None:
            cmds.append(f"CH{c}:PRObe:GAIN {probe_gain}")
        if scale is not None:
            cmds.append(f"CH{c}:SCAle {scale}")
        if position is not None:
            cmds.append(f"CH{c}:POSition {position}")
        if offset is not None:
            cmds.append(f"CH{c}:OFFSet {offset}")
        if coupling is not None:
            cmds.append(f"CH{c}:COUPling {coupling}")
        for cmd in cmds:
            self.w(cmd)

    def set_horizontal(self, scale=None, record=None):
        if record is not None:
            self.w(f"HORizontal:RECOrdlength {int(record)}")
        if scale is not None:
            self.w(f"HORizontal:SCAle {scale}")

    def set_trigger(self, source=None, level=None, mode=None, slope=None):
        if source is not None:
            self.w(f"TRIGger:A:EDGE:SOURce {source}")
        if level is not None:
            src = source or self.q("TRIGger:A:EDGE:SOURce?")
            self.w(f"TRIGger:A:LEVel:{src} {level}")
        if mode is not None:
            self.w(f"TRIGger:A:MODe {mode}")
        if slope is not None:
            self.w(f"TRIGger:A:EDGE:SLOpe {slope}")

    def autoscale_channel(self, c: int, v: np.ndarray, margin=1.25, divs=8):
        """Riscala CH c sul segnale v (in volt, PRIMA della correzione /2)."""
        vmin, vmax = float(np.min(v)), float(np.max(v))
        span = max((vmax - vmin) * margin, 1e-3)
        self.set_channel(c, scale=span / divs, position=0.0, offset=(vmax + vmin) / 2)

    def run(self):
        """Ritorna alla modalita' continua (per l'uso dal pannello frontale)."""
        self.w("ACQuire:STOPAfter RUNSTop;:ACQuire:STATE RUN")

    # ---------------------------------------------------------- acquisizione
    def acquire(self, channels=(1, 2, 3, 4), timeout=10.0, force_after=None,
                correction_50ohm=False, width=2, keep_raw=False) -> dict:
        """
        Acquisisce un record nuovo (sequenza singola) e legge i canali richiesti.

        force_after: se il trigger non arriva entro questi secondi, forza il trigger
            (con la media: dopo il tempo atteso per le navg acquisizioni, poi ogni 0.2 s;
            le tracce forzate hanno fase casuale e la media non e' sincronizzata).
        correction_50ohm: divide per 2 come in TBS2000B.py (vedi nota in README).

        Dati a 2 byte: in SAMPLE il byte basso e' 0, in AVERAGE contiene i bit in piu' della media.
        Il TBS dichiara BYT_Or MSB ma invia il byte meno significativo per primo (verificato:
        letti big-endian i valori stanno in 0..255).
        width=1: un byte per punto (solo in SAMPLE: nessuna perdita, trasferimento dimezzato).
        keep_raw=True: aggiunge out["raw"][c] = (codici, ymult, yoff, yzero).

        Ritorna {"t": array [s], "CH1": array [V], ..., "meta": {...}}.
        """
        with self.lock:
            ins = self.instr
            navg = self.navg
            t_rec = float(ins.query("HORizontal:SCAle?")) * 16  # 2000 punti = 16 div su TBS2104B
            # in media il TBS impiega ~0.23 s per acquisizione (misurato), non t_rec
            timeout = max(timeout, navg * (t_rec + 0.5) + 5)
            ins.write("ACQuire:STOPAfter SEQuence;:ACQuire:STATE ON")
            t0 = t_prog = time.monotonic()
            nacq, nforced = -1, 0
            # forza il trigger solo se il contatore delle acquisizioni resta fermo per
            # force_after secondi (nessun trigger): non interrompe una media che procede
            while ins.query("ACQuire:STATE?").strip() != "0":
                now = time.monotonic()
                k = int(ins.query("ACQuire:NUMACq?"))
                if k != nacq:
                    nacq, t_prog = k, now
                elif force_after is not None and now - t_prog > force_after:
                    ins.write("TRIGger FORCe")
                    nforced += 1
                    t_prog = now
                if now - t0 > timeout:
                    raise TimeoutError("acquisizione non completata (trigger?)")
                time.sleep(0.02)
            rec = int(float(ins.query("HORizontal:RECOrdlength?")))
            if width not in (1, 2):
                raise ValueError("width 1 o 2")
            ins.write(f"DATa:ENCdg RIBinary;:DATa:WIDth {width};:DATa:STARt 1;:DATa:STOP {rec}")
            out = {"meta": {"forced": nforced > 0, "n_forced": nforced, "navg": navg,
                            "record": rec, "t_acq": time.time()}}
            t = None
            for c in channels:
                ins.write(f"DATa:SOUrce CH{c}")
                pre = ins.query("WFMOutpre?").split(";")
                raw = ins.query_binary_values("CURVe?", datatype="h" if width == 2 else "b",
                                              is_big_endian=False, container=np.array,
                                              expect_termination=True)
                xincr, xzero = float(pre[9]), float(pre[10])
                ymult, yoff, yzero = float(pre[13]), float(pre[14]), float(pre[15])
                v = (raw.astype(float) - yoff) * ymult + yzero
                if correction_50ohm:
                    v = v / 2
                out[f"CH{c}"] = v
                if t is None:
                    t = xzero + np.arange(len(v)) * xincr
                # fondo scala del convertitore (8 bit -128..127, qui x256): segnala il clipping
                k = 256 if width == 2 else 1
                out["meta"][f"CH{c}_clip"] = bool(np.any(raw >= 127 * k) or np.any(raw <= -128 * k))
                # lsb del convertitore a 8 bit (la media lo migliora di ~sqrt(navg) sul rumore)
                out["meta"][f"CH{c}_lsb"] = k * ymult / (2 if correction_50ohm else 1)
                if keep_raw:
                    out.setdefault("raw", {})[c] = (raw, ymult, yoff, yzero)
            out["t"] = t
            return out
