"""
Spettro di rumore (PSD) delle uscite SQUID dai record del TBS2104B.

Campionamento: record da 200 000 punti a 100 us/div -> 125 MS/s per 1.6 ms (verificato).
- Nyquist 62.5 MHz > 50 MHz. Il TBS decima senza filtro antialiasing, ma l'elettronica XXF-1
  ha banda <= 20 MHz: confrontata con 1 GS/s la PSD a 125 MS/s coincide entro il 5 % fra
  0.1 e 45 MHz (27/11/2026, ch2). A 12.5 MS/s invece il rumore ripiegato alza la PSD del 10-15 %:
  per questo non si usano campionamenti lenti per le basse frequenze.
- Il limite in basso viene dalla durata del record (1.6 ms): un record non puo' contenere
  finestre piu' lunghe, e i record non sono contigui nel tempo.

Welch (finestra di Hann, sovrapposizione 50 %, sottrazione della media) con due lunghezze di
finestra sugli stessi record:
- LF: 2**17 punti = 1.05 ms, risoluzione 954 Hz, 2 finestre per record, usata da ~1 kHz a 200 kHz;
- HF: 2**12 punti = 33 us, risoluzione 30.5 kHz, 96 finestre per record, da 200 kHz a 50 MHz
  (stessi dati, varianza ~50 volte minore dove la risoluzione fine non serve).
Il numero di finestre richiesto si riferisce alle finestre LF: servono n_finestre / 2 record.

Il buffer dei record sta su disco (codici a 8 bit del convertitore + scala per record): la PSD
viene dalla media delle PSD dei record validi (stessa configurazione dell'elettronica e scala
dell'oscilloscopio), quindi arriva in ritardo di n_record x ~tempo di trasferimento.
"""
import json
import time
from pathlib import Path

import numpy as np
from scipy import signal

REC = 200_000
HSCALE = 100e-6          # s/div -> 125 MS/s con 200 000 punti
FS_EXPECTED = 125e6
NPS_LF = 2 ** 17
NPS_HF = 2 ** 12
F_MIN = 900.0            # primo bin LF utile (954 Hz)
F_SPLIT = 2e5
F_MAX = 5e7
CHANNELS = (1, 2, 3)


def windows_per_record(n=REC, nps=NPS_LF):
    """Finestre con sovrapposizione del 50 % in un record di n punti."""
    return (n - nps) // (nps // 2) + 1 if n >= nps else 0


def frequencies(fs=FS_EXPECTED, n=REC):
    """Asse delle frequenze dello spettro combinato (LF sotto F_SPLIT, HF sopra)."""
    flf = np.fft.rfftfreq(min(NPS_LF, n), 1 / fs)
    fhf = np.fft.rfftfreq(NPS_HF, 1 / fs)
    mlf = (flf >= F_MIN) & (flf < F_SPLIT)
    mhf = (fhf >= F_SPLIT) & (fhf <= min(F_MAX, fs / 2))
    return np.concatenate([flf[mlf], fhf[mhf]]), mlf, mhf


def record_psd(v, fs):
    """PSD unilatera [V^2/Hz] di un record (Welch a due risoluzioni). Ritorna (f, P)."""
    v = np.asarray(v, float)
    f, mlf, mhf = frequencies(fs, len(v))
    nlf = min(NPS_LF, len(v))
    _, plf = signal.welch(v, fs=fs, window="hann", nperseg=nlf, noverlap=nlf // 2,
                          detrend="constant", scaling="density")
    _, phf = signal.welch(v, fs=fs, window="hann", nperseg=NPS_HF, noverlap=NPS_HF // 2,
                          detrend="constant", scaling="density")
    return f, np.concatenate([plf[mlf], phf[mhf]])


def scale_for(std, current=None, clip=False):
    """Scala verticale [V/div] (sequenza 1-2-5) per rumore di deviazione standard std:
    fondo scala del TBS ~ +-5 div, quindi >= 1.3 sigma/div (6.5 sigma). Cambia solo se la
    scala attuale satura, e' troppo stretta o piu' larga del doppio del necessario (isteresi)."""
    steps = [k * 10.0 ** e for e in range(-3, 1) for k in (1, 2, 5)]
    target = next((s for s in steps if s >= 1.3 * std), steps[-1])
    if current is None:
        return target
    if clip:
        return max(target, next((s for s in steps if s > current * 1.01), steps[-1]))
    if current < 1.3 * std or current > 2 * target:
        return target
    return current


class NoiseBuffer:
    """Buffer circolare su disco di record a 8 bit per CH1-3, con la PSD di ogni record in memoria.

    File: DIR/noise_buffer.npy (int8, n_rec x 3 x REC) e DIR/noise_buffer.json (scale, chiavi,
    tempi di ogni record). Per ricostruire le tensioni: (codice - yoff) * ymult + yzero, in volt:
    letture grezze dell'oscilloscopio a 1 MOhm (senza ÷2); il server le riporta alla tensione di linea."""

    def __init__(self, path: Path, n_rec: int):
        self.path = Path(path)
        self.n_rec = 0
        self.data = None
        self.resize(n_rec)

    def resize(self, n_rec: int):
        n_rec = int(n_rec)
        if n_rec == self.n_rec:
            return
        old = None
        if self.data is not None and self.count:
            # tengo i record piu' recenti
            order = sorted(range(self.n_rec), key=lambda i: self.meta[i]["t"] if self.meta[i] else -1)
            keep = [i for i in order if self.meta[i]][-n_rec:]
            old = ([np.array(self.data[i]) for i in keep], [self.meta[i] for i in keep],
                   [self.psd[i] for i in keep])
        self.data = None
        self.data = np.lib.format.open_memmap(self.path.with_suffix(".npy"), mode="w+", dtype=np.int8,
                                              shape=(n_rec, len(CHANNELS), REC))
        self.meta = [None] * n_rec
        self.psd = [None] * n_rec
        self.n_rec, self.next = n_rec, 0
        if old:
            for d, m, p in zip(*old):
                self.data[self.next] = d
                self.meta[self.next], self.psd[self.next] = m, p
                self.next = (self.next + 1) % n_rec
        self._write_meta()

    @property
    def count(self):
        return sum(m is not None for m in self.meta)

    def add(self, codes: dict, scaling: dict, fs: float, keys: dict, valid: dict):
        """codes[c]: int8 (REC,), scaling[c] = (ymult, yoff, yzero), keys[c]: configurazione,
        valid[c]: False se il record di quel canale non va usato (es. saturato)."""
        i = self.next
        f = None
        psd = {}
        for j, c in enumerate(CHANNELS):
            self.data[i, j] = codes[c]
            ymult, yoff, yzero = scaling[c]
            v = (codes[c].astype(float) - yoff) * ymult + yzero
            f, psd[c] = record_psd(v, fs)
        self.data.flush()
        self.meta[i] = {"t": time.time(), "fs": fs, "keys": {str(c): keys[c] for c in CHANNELS},
                        "valid": {str(c): bool(valid[c]) for c in CHANNELS},
                        "scaling": {str(c): list(scaling[c]) for c in CHANNELS}}
        self.psd[i] = psd
        self.f = f
        self.next = (i + 1) % self.n_rec
        self._write_meta()

    def average(self, c: int, key: str):
        """Media delle PSD dei record validi con la configurazione key. Ritorna (P, n_record)."""
        sel = [self.psd[i][c] for i, m in enumerate(self.meta)
               if m and m["valid"][str(c)] and m["keys"][str(c)] == key]
        if not sel:
            return None, 0
        return np.mean(sel, axis=0), len(sel)

    def _write_meta(self):
        info = {"description": "buffer dei record di rumore (vedi squidctl/noise.py)",
                "shape": [self.n_rec, len(CHANNELS), REC], "channels": list(CHANNELS),
                "next": self.next, "records": self.meta}
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(info))
        tmp.replace(self.path.with_suffix(".json"))
