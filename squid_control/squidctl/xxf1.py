"""
Driver per l'elettronica SQUID Magnicon XXF-1 (3 canali), protocollo seriale
ricostruito dalle catture USB (vedi ../docs/protocollo_magnicon_xxf1.md).

Livello fisico: FTDI FT232R, VID 0x0403 PID 0xC7A1, 57600 baud 7E1.
Su Linux serve il driver ftdi_sio agganciato al PID personalizzato
(vedi ../setup/install_udev.sh), poi la porta e' /dev/ttyUSBx (o /dev/magnicon).

Le scale fisiche sono quelle del protocollo ricostruito: approssimate.
Tutte le scritture passano da write_field(), che rilegge il dump z8 e
controlla che il campo abbia il valore atteso.
"""
import threading
import time

import serial
import serial.tools.list_ports

VID, PID = 0x0403, 0xC7A1
ACK = "|0AC"

# ---------------------------------------------------------------- frame ----


def checksum(s: str) -> str:
    """Somma dei codici ASCII modulo 256, 2 cifre hex maiuscole."""
    return f"{sum(s.encode('ascii')) & 0xFF:02X}"


def frame(channel: int, letter: str, sub: int, data: str = "") -> bytes:
    body = f"<{channel:02X}{letter}{sub:X}{data}"
    return (body + checksum(body) + "\r").encode("ascii")


def parse_reply(raw: str):
    """'>dati CS' oppure '|0 CS' -> (tipo, dati). Solleva IOError se non valida."""
    raw = raw.rstrip("\r")
    if len(raw) < 3 or raw[0] not in ">|":
        raise IOError(f"risposta non valida: {raw!r}")
    if checksum(raw[:-2]) != raw[-2:]:
        raise IOError(f"checksum errato: {raw!r}")
    return raw[0], raw[1:-2]


# ------------------------------------------------------------ registri ----
# (lettera, sotto-indice, posizione nel dump, numero di cifre)
# La stringa dati di una scrittura ha lo stesso formato del campo nel dump
# (verificato sulle 329 scritture della cattura 2).
FIELDS = {
    "a":   ("a", 0, 0, 7),    # interruttori di configurazione (28 bit)
    "b":   ("b", 0, 7, 1),    # modo 0 AMP, 1 FLL
    "c":   ("c", 0, 8, 5),    # Ib
    "Io":  (None, 0, 13, 3),  # Io: comando ignoto, sola lettura
    "e":   ("e", 0, 16, 3),   # IoTC
    "f":   ("f", 0, 19, 3),   # Vb
    "g":   ("g", 0, 22, 6),   # Vo + ?
    "h":   ("h", 0, 28, 3),   # VoTC
    "j":   ("j", 0, 35, 3),   # Phib
    "m":   ("m", 0, 45, 2),   # GBP
    "n0":  ("n", 0, 47, 1),   # Rf @ Amp
    "n1":  ("n", 1, 48, 1),   # Rf @ FLL
    "q":   ("q", 0, 64, 5),   # I ausiliaria
    "r":   ("r", 0, 69, 3),   # PhiX
    "t":   ("t", 0, 74, 1),   # Digital Aux
    "u":   ("u", 0, 75, 10),  # heater: NON scrivere
    "v0":  ("v", 0, 85, 7),   # frequenza base generatori
    "v1":  ("v", 1, 92, 8),   # generatore 1
    "v2":  ("v", 2, 100, 8),  # generatore 2
    "v4":  ("v", 4, 108, 1),  # accensione generatori (bit0 G1, bit1 G2, bit2 monitor)
    "w":   ("w", 0, 109, 10), # overload
    "U":   ("U", 0, 143, 3),  # AC gain
    "S":   ("S", 0, 146, 2),  # amplificatore: guadagno, banda
    "Q":   ("Q", 0, 149, 2),  # interruttori sorgenti
    "O":   ("O", 0, 151, 1),  # integrator reset
    "P":   ("P", 0, 152, 12), # impulsi di calibrazione
}
DUMP_LEN = 164  # cifre utili usate dalla mappa (il dump reale e' piu' lungo)

RF_TABLE = ["OFF", "0.70", "0.75", "0.91", "1.00", "2.14", "2.31", "2.73", "3.00",
            "7.00", "7.50", "9.10", "10.0", "23.1", "30.0", "100"]  # kOhm
# Gain Bandwidth Product [GHz], indice = registro m (ordine del menu, manuale XXF-1 p. 62)
GBP_TABLE = ["0.23", "0.27", "0.30", "0.38", "0.47", "0.55", "0.66", "0.82", "1.04", "1.28",
             "1.50", "1.80", "2.25", "2.80", "3.30", "4.00", "5.00", "6.20", "7.20"]
AMP_GAIN = [1100, 1400, 1700, 2000]
# Amp Bandwidth: codice nel registro S (cifra 1). Nel menu "ac Amp OFF" e' la prima voce (codice 6)
AMP_BW = ["0.2 MHz", "0.7 MHz", "1.5 MHz", "3.5 MHz", "20 MHz", "Full", "acAmp OFF"]
# RfX @ Amp (bit 3-2) e @ FLL (bit 1-0) del registro a. A riposo 00 = OFF; SQUIDViewer scrive 01
# per "OFF" (cattura 2). Ext. Flux @ Amp (bit 11-10) e @ FLL (bit 16-15): codici dalla cattura 2.
RFX_CODES = {"OFF": 0b01, "2.5": 0b11, "10": 0b10}
EXTFLUX_CODES = {"OFF": 0b00, "2.0": 0b11, "2.5": 0b01, "10": 0b10}
A_FIELDS = {"RfX_amp": (2, RFX_CODES), "RfX_fll": (0, RFX_CODES),
            "ExtFlux_amp": (10, EXTFLUX_CODES), "ExtFlux_fll": (15, EXTFLUX_CODES)}
GEN_SOURCE = {0: "Ib", 2: "Vb", 4: "I", 5: "PhiX", 6: "Phib"}
GEN_WAVE = ["triangle", "sawtooth+", "sawtooth-", "square", "sine", "noise"]
GEN_PHASE = [0, 90, 180, 270]
DIGAUX = ["OFF", "OVL", "Gen.Clock"]

# scale [codice per unita'] dal protocollo (approssimate)
K_IB = 91.0      # codice / uA       (12 bit, 0...45 uA)
K_VB = 2.408     # codice / uV       (12 bit)
K_PHIB = 16.44    # codice / uA (offset 0x800); 16.44 dai 3 canali di preClaude.stp
K_PHIX = 16.70   # codice / uA (offset 0x800); 16.69-16.72 dai 3 canali, scritture 5 e 10 uA
# I ausiliaria (registro q): "2" + codice 12 bit + cifra range (0 LOW, 1 HIGH)
K_I = {"LOW": 65.4, "HIGH": 16.4}  # codice / uA; LOW da 10 e 20 uA, HIGH da un solo punto (20 uA)
# ampiezza pp dei generatori, codice / unita' della sorgente
K_GEN = {"Phib": K_PHIB, "Ib": K_IB}

A_BITS = {
    "IoAdjust": 23, "InTermAmp": 22, "PhibConnected": 21, "LineShunt": 20,
    # bit 19 = 1 a riposo, con "PhiX disconnect: ON" negli .stp; l'azione "PhiX disconnect"
    # della cattura 2 lo azzera -> 1 = PhiX scollegato (il protocollo ipotizzava il contrario)
    "PhiXDisconnect": 19, "ExtFluxTerm": 18, "OutCouplingAC": 13, "SquidDummy": 12,
    "InTermFLL": 9, "SquidGainNeg": 8, "AmpGainPos": 7,
}


def _a_field(a: int, name: str) -> str:
    """Campo a 2 bit del registro a -> etichetta del menu (kOhm). 00 per RfX = OFF (riposo)."""
    shift, codes = A_FIELDS[name]
    v = a >> shift & 0b11
    if v == 0:
        return "OFF"
    inv = {c: k for k, c in codes.items()}
    return inv.get(v, f"?{v:02b}")


def split_dump(dump: str) -> dict:
    """Dump z8 (stringa hex) -> {nome campo: stringa}."""
    if len(dump) < DUMP_LEN:
        raise IOError(f"dump troppo corto ({len(dump)} cifre)")
    return {k: dump[pos:pos + n] for k, (_, _, pos, n) in FIELDS.items()}


def decode_dump(dump: str) -> dict:
    """Dump z8 -> parametri fisici (unita' nei nomi). Scale approssimate."""
    f = split_dump(dump)
    a = int(f["a"], 16)
    v1, v2 = f["v1"], f["v2"]

    def gen(s):
        src = int(s[0], 16)
        name = GEN_SOURCE.get(src, f"?{src}")
        wave = int(s[1], 16)
        amp_code = int(s[3:6], 16)
        k = K_GEN.get(name)
        return {
            "source": name,
            "wave": GEN_WAVE[wave & 7] if (wave & 7) < len(GEN_WAVE) else f"?{wave}",
            "half_offset": bool(wave & 8),
            "amp_code": amp_code,
            "amp_pp": round(amp_code / k, 3) if k else None,
            "phase_deg": GEN_PHASE[int(s[6], 16) & 3],
            "div_index": int(s[7], 16),
            "raw": s,
        }

    S = f["S"]
    Q = f["Q"]
    v4 = int(f["v4"], 16)
    out = {
        "mode": "FLL" if f["b"] == "1" else "AMP",
        "Ib_uA": round(int(f["c"][1:4], 16) / K_IB, 3),
        "Vb_uV": round(int(f["f"], 16) / K_VB, 2),
        "Phib_uA": round((int(f["j"], 16) - 0x800) / K_PHIB, 3),
        "PhiX_uA": round((int(f["r"], 16) - 0x800) / K_PHIX, 3),
        "I_range": "HIGH" if int(f["q"][4], 16) & 1 else "LOW",
        "I_uA": round(int(f["q"][1:4], 16) / K_I["HIGH" if int(f["q"][4], 16) & 1 else "LOW"], 3),
        "PhiX_disconnected": bool(a >> 19 & 1),
        "Rf_amp_kOhm": RF_TABLE[int(f["n0"], 16)],
        "Rf_fll_kOhm": RF_TABLE[int(f["n1"], 16)],
        "gbp_index": int(f["m"], 16),
        "gbp_GHz": GBP_TABLE[int(f["m"], 16)] if int(f["m"], 16) < len(GBP_TABLE) else f["m"],
        "in_term_amp": bool(a >> 22 & 1),
        "in_term_fll": bool(a >> 9 & 1),
        "amp_gain_positive": bool(a >> 7 & 1),
        "squid_gain_negative": bool(a >> 8 & 1),
        **{k: _a_field(a, k) for k in A_FIELDS},
        "amp_gain": AMP_GAIN[int(S[0], 16) & 3],
        "amp_bw": AMP_BW[int(S[1], 16)] if int(S[1], 16) < len(AMP_BW) else S[1],
        "digital_aux": DIGAUX[int(f["t"], 16)] if int(f["t"], 16) < 3 else f["t"],
        "Ib_to_zero": bool(int(Q[1], 16) & 1),
        "Vb_to_zero": bool(int(Q[1], 16) & 2),
        "Phib_to_zero": bool(int(Q[1], 16) & 8),
        # Q cifra 0: "Set To Zero" della Source palette (negli .stp "I on/off", "PhiX on/off").
        # Verificato per I: bit = 1 -> I azzerata, la modulazione V-Phi sparisce. PhiX per analogia.
        "I_to_zero": bool(int(Q[0], 16) & 1),
        "PhiX_to_zero": bool(int(Q[0], 16) & 2),
        "int_reset": f["O"] == "1",
        "gen1_on": bool(v4 & 1),
        "gen2_on": bool(v4 & 2),
        "gen_monitor_on": bool(v4 & 4),
        "gen1": gen(v1),
        "gen2": gen(v2),
        "gen_base_raw": f["v0"],
        "a_raw": f["a"],
        "a_bits": {k: bool(a >> b & 1) for k, b in A_BITS.items()},
    }
    return out


def adc_to_phys(code_hex: dict) -> dict:
    """Letture x8, xA, xB (codici hex) -> grandezze fisiche."""
    out = {}
    if "x8" in code_hex:
        out["T_C"] = (int(code_hex["x8"], 16) - 594) / 2
    if "xA" in code_hex:
        out["V_minus_Vb_uV"] = (int(code_hex["xA"], 16) - 512) * 2
    if "xB" in code_hex:
        out["OUT_V"] = round((int(code_hex["xB"], 16) - 512) * 0.02, 3)
    return out


# ---------------------------------------------------------------- driver ----


def find_port():
    for p in serial.tools.list_ports.comports():
        if p.vid == VID and p.pid == PID:
            return p.device
    return None


class XXF1:
    """
    Accesso seriale all'elettronica. Thread-safe (un lock per tutti i comandi).

    >>> e = XXF1()            # cerca la porta per VID/PID
    >>> e.ident(1)
    >>> e.status(1)           # dump decodificato + ADC
    """

    CHANNELS = (1, 2, 3)
    GAP = 0.015  # s tra comandi, come SQUIDViewer

    def __init__(self, port: str = None, timeout: float = 0.5):
        port = port or find_port()
        if port is None:
            raise IOError("porta Magnicon non trovata (driver ftdi_sio non agganciato? "
                          "vedi setup/install_udev.sh)")
        self.port_name = port
        self.port = serial.Serial(port, 57600, bytesize=serial.SEVENBITS,
                                  parity=serial.PARITY_EVEN, stopbits=serial.STOPBITS_ONE,
                                  timeout=timeout, xonxoff=False, rtscts=False)
        self.lock = threading.Lock()
        self._last = 0.0
        self.log = []  # ultimi frame scambiati (per debug)

    def close(self):
        self.port.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
        return False

    # ----------------------------------------------------------- basso livello
    def _xfer(self, fr: bytes) -> str:
        with self.lock:
            dt = time.monotonic() - self._last
            if dt < self.GAP:
                time.sleep(self.GAP - dt)
            self.port.reset_input_buffer()
            self.port.write(fr)
            raw = self.port.read_until(b"\r").decode("ascii", "replace")
            self._last = time.monotonic()
        self.log.append((time.time(), fr.decode().rstrip("\r"), raw.rstrip("\r")))
        del self.log[:-200]
        if not raw.endswith("\r"):
            raise IOError(f"timeout: nessuna risposta a {fr!r} (ricevuto {raw!r})")
        return raw

    def read(self, channel: int, letter: str, sub: int = 0) -> str:
        """Lettura: sotto-indice con bit 3 alto. Ritorna i dati (stringa hex)."""
        kind, data = parse_reply(self._xfer(frame(channel, letter, sub | 8)))
        if kind != ">":
            raise IOError(f"attesa risposta '>' a {letter}{sub|8:X}, ricevuto {kind}{data}")
        return data

    def write_raw(self, channel: int, letter: str, sub: int, data: str):
        kind, d = parse_reply(self._xfer(frame(channel, letter, sub & 7, data)))
        if kind != "|" or d != "0":
            raise IOError(f"scrittura {letter}{sub}{data} non confermata: {kind}{d}")

    # ------------------------------------------------------------- letture
    def ident(self, channel: int) -> dict:
        d = self.read(channel, "T", 0)
        return {"raw": d, "type": d[0:4], "case": int(d[4:7], 16),
                "board": int(d[7:11], 16), "fw": f"{int(d[11:13])}.{int(d[13:15])}"}

    def dump(self, channel: int) -> str:
        return self.read(channel, "z", 0)

    def adc(self, channel: int, which=("x8", "xA", "xB")) -> dict:
        codes = {w: self.read(channel, "x", int(w[1], 16) & 7) for w in which}
        return adc_to_phys(codes) | {"codes": codes}

    def status(self, channel: int) -> dict:
        d = self.dump(channel)
        return {"channel": channel, "dump": d, "params": decode_dump(d),
                "adc": self.adc(channel)}

    # ----------------------------------------------------------- scritture
    def write_field(self, channel: int, name: str, value: str, verify: bool = True):
        """Scrive il campo `name` (vedi FIELDS) con la stringa hex `value` e
        verifica sul dump. Ritorna il dump dopo la scrittura."""
        letter, sub, pos, n = FIELDS[name]
        if letter is None or name in ("u",):
            raise ValueError(f"campo {name} non scrivibile da qui")
        value = value.upper()
        if len(value) != n or any(c not in "0123456789ABCDEF" for c in value):
            raise ValueError(f"{name}: attese {n} cifre hex, dato {value!r}")
        self.write_raw(channel, letter, sub, value)
        if not verify:
            return None
        d = self.dump(channel)
        got = d[pos:pos + n]
        if got != value:
            raise IOError(f"verifica fallita ch{channel} {name}: scritto {value}, letto {got}")
        return d

    # setter fisici. I limiti sono di sicurezza sulle grandezze, non dell'hardware.
    def set_Ib(self, ch, uA):
        if not 0 <= uA <= 40:
            raise ValueError("Ib fuori da [0, 40] uA")
        return self.write_field(ch, "c", f"0{round(uA * K_IB):03X}0")

    def set_Vb(self, ch, uV):
        if not 0 <= uV <= 1000:
            raise ValueError("Vb fuori da [0, 1000] uV")
        return self.write_field(ch, "f", f"{round(uV * K_VB):03X}")

    def set_Phib(self, ch, uA):
        if not -120 <= uA <= 120:
            raise ValueError("Phib fuori da [-120, 120] uA")
        return self.write_field(ch, "j", f"{0x800 + round(uA * K_PHIB):03X}")

    def set_PhiX(self, ch, uA):
        if not -120 <= uA <= 120:
            raise ValueError("PhiX fuori da [-120, 120] uA")
        return self.write_field(ch, "r", f"{0x800 + round(uA * K_PHIX):03X}")

    def set_I(self, ch, uA, rng: str = None):
        """I ausiliaria. rng 'LOW'/'HIGH' (default: quello attuale). Mantiene la prima cifra del campo."""
        q = split_dump(self.dump(ch))["q"]
        rng = (rng or ("HIGH" if int(q[4], 16) & 1 else "LOW")).upper()
        lim = {"LOW": 60, "HIGH": 200}[rng]
        if not 0 <= uA <= lim:
            raise ValueError(f"I fuori da [0, {lim}] uA (range {rng})")
        code = round(uA * K_I[rng])
        return self.write_field(ch, "q", f"{q[0]}{code:03X}{1 if rng == 'HIGH' else 0}")

    def set_switches(self, ch, **sw):
        """Interruttori del registro Q (lettura-modifica-scrittura).
        Chiavi: I_to_zero, PhiX_to_zero, Ib_to_zero, Vb_to_zero, Phib_to_zero."""
        bits = {"I_to_zero": (0, 1), "PhiX_to_zero": (0, 2), "Ib_to_zero": (1, 1),
                "Vb_to_zero": (1, 2), "Phib_to_zero": (1, 8)}
        q = [int(c, 16) for c in split_dump(self.dump(ch))["Q"]]
        for k, on in sw.items():
            d, m = bits[k]
            q[d] = (q[d] | m) if on else (q[d] & ~m)
        return self.write_field(ch, "Q", f"{q[0]:X}{q[1]:X}")

    def set_PhiX_disconnect(self, ch, disconnect: bool):
        """Bit 19 del registro a (1 = PhiX scollegato, vedi A_BITS). Lettura-modifica-scrittura."""
        a = int(split_dump(self.dump(ch))["a"], 16)
        a = (a | 1 << 19) if disconnect else (a & ~(1 << 19))
        return self.write_field(ch, "a", f"{a:07X}")

    def set_mode_cfg(self, ch, **cfg):
        """Impostazioni della Mode palette, solo quelle passate. Chiavi:
        in_term_amp, in_term_fll, amp_gain_positive, squid_gain_negative (bool);
        RfX_amp, RfX_fll ("OFF", "2.5", "10"); ExtFlux_amp, ExtFlux_fll ("OFF", "2.0", "2.5", "10");
        Rf_amp_kOhm, Rf_fll_kOhm (voce di RF_TABLE); amp_gain (1100...2000); amp_bw (voce di AMP_BW);
        gbp_GHz (voce di GBP_TABLE); mode ("AMP"/"FLL", scritto per ultimo).
        Ogni registro viene scritto una sola volta e verificato sul dump."""
        f = split_dump(self.dump(ch))
        done = []
        bits = {"in_term_amp": 22, "in_term_fll": 9, "amp_gain_positive": 7, "squid_gain_negative": 8}
        a0 = a = int(f["a"], 16)
        for k, b in bits.items():
            if k in cfg:
                a = (a | 1 << b) if cfg[k] else (a & ~(1 << b))
        for k, (shift, codes) in A_FIELDS.items():
            if k in cfg:
                a = (a & ~(0b11 << shift)) | (codes[str(cfg[k])] << shift)
        if a != a0:
            self.write_field(ch, "a", f"{a:07X}")
            done.append("a")
        for k, field in (("Rf_amp_kOhm", "n0"), ("Rf_fll_kOhm", "n1")):
            if k in cfg:
                self.write_field(ch, field, f"{RF_TABLE.index(str(cfg[k])):X}")
                done.append(field)
        if "amp_gain" in cfg or "amp_bw" in cfg:
            g = AMP_GAIN.index(int(cfg["amp_gain"])) if "amp_gain" in cfg else int(f["S"][0], 16)
            bw = AMP_BW.index(cfg["amp_bw"]) if "amp_bw" in cfg else int(f["S"][1], 16)
            self.write_field(ch, "S", f"{g:X}{bw:X}")
            done.append("S")
        if "gbp_GHz" in cfg:
            self.write_field(ch, "m", f"{GBP_TABLE.index(str(cfg['gbp_GHz'])):02X}")
            done.append("m")
        if "mode" in cfg:
            self.set_mode(ch, cfg["mode"])
            done.append("b")
        return done

    def set_mode(self, ch, mode: str):
        return self.write_field(ch, "b", {"AMP": "0", "FLL": "1"}[mode.upper()])

    def set_generator(self, ch, gen: int = 1, source="Phib", wave="triangle",
                      amp_pp=None, phase_deg=0, div_index=0, half_offset=False, amp_code=None):
        """Configura il generatore `gen` (1 o 2). amp_pp nell'unita' della sorgente
        (uA per Phib e Ib). Non lo accende: usare gen_enable()."""
        src = {v: k for k, v in GEN_SOURCE.items()}[source]
        w = GEN_WAVE.index(wave) | (8 if half_offset else 0)
        if amp_code is None:
            amp_code = round(amp_pp * K_GEN[source])
        if not 0 <= amp_code <= 0xFFF:
            raise ValueError("ampiezza fuori scala")
        value = f"{src:X}{w:X}0{amp_code:03X}{GEN_PHASE.index(phase_deg):X}{div_index:X}"
        return self.write_field(ch, f"v{gen}", value)

    def gen_enable(self, ch, g1: bool, g2: bool = False, monitor: bool = True):
        return self.write_field(ch, "v4", f"{int(g1) | int(g2) << 1 | int(monitor) << 2:X}")
