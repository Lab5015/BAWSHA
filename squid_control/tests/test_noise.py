"""Test di squidctl.noise con soluzioni note (senza hardware): python tests/test_noise.py"""
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from squidctl import noise  # noqa: E402

fs, n = noise.FS_EXPECTED, noise.REC
rng = np.random.default_rng(1)

# 1) parametri: finestre per record, asse delle frequenze
assert noise.windows_per_record() == 2, noise.windows_per_record()
assert noise.windows_per_record(nps=noise.NPS_HF) == 96
f, _, _ = noise.frequencies(fs, n)
print(f"frequenze: {len(f)} bin da {f[0]:.0f} Hz a {f[-1]/1e6:.2f} MHz, "
      f"risoluzione {fs/noise.NPS_LF:.0f} Hz sotto {noise.F_SPLIT/1e3:.0f} kHz, {fs/noise.NPS_HF/1e3:.1f} kHz sopra")
assert 900 < f[0] < 1000 and 49.9e6 < f[-1] <= 50e6

# 2) rumore bianco: PSD unilatera attesa 2 sigma^2 / fs, su 20 record
sigma = 0.02
P = np.mean([noise.record_psd(rng.normal(0, sigma, n), fs)[1] for _ in range(20)], axis=0)
expected = 2 * sigma ** 2 / fs
for a, b in ((1e3, 1e4), (1e4, 2e5), (2e5, 1e6), (1e6, 1e7), (1e7, 5e7)):
    m = (f >= a) & (f < b)
    r = P[m].mean() / expected
    # errore atteso sulla media: 1/sqrt(finestre x bin) (Hann con 50 %: un po' di correlazione)
    nw = 20 * (2 if b <= noise.F_SPLIT else 96)
    err = 1.5 / np.sqrt(nw * m.sum())
    print(f"bianco {a:.0e}-{b:.0e} Hz: PSD/attesa = {r:.4f} (tolleranza {3*err:.4f})")
    assert abs(r - 1) < 3 * err + 1e-3, (a, b, r)

# 3) riga sinusoidale: potenza integrata = A^2/2 (scaling density e ENBW di Hann corretti)
for f0, A in ((5.3e3, 1e-3), (3.1e6, 1e-3)):
    t = np.arange(n) / fs
    v = A * np.sin(2 * np.pi * f0 * t) + rng.normal(0, 1e-6, n)
    ff, PP = noise.record_psd(v, fs)
    df = fs / (noise.NPS_LF if f0 < noise.F_SPLIT else noise.NPS_HF)
    m = np.abs(ff - f0) < 4 * df
    pw = PP[m].sum() * df
    print(f"riga {f0/1e3:.1f} kHz: potenza {pw:.4e} V^2, attesa {A**2/2:.4e} ({pw/(A**2/2)-1:+.2%})")
    assert abs(pw / (A ** 2 / 2) - 1) < 0.02

# 4) buffer su disco: media per configurazione, record non validi, cambio di dimensione
with tempfile.TemporaryDirectory() as d:
    b = noise.NoiseBuffer(Path(d) / "buf", 3)
    sc = (1e-3, 0.0, 0.0)   # 1 mV per codice
    for i in range(5):
        codes = {c: rng.integers(-20, 21, n).astype(np.int8) for c in noise.CHANNELS}
        keys = {1: "A", 2: "A" if i < 2 else "B", 3: "A"}
        b.add(codes, {c: sc for c in noise.CHANNELS}, fs, keys, {1: True, 2: True, 3: i != 4})
    assert b.count == 3
    assert b.average(1, "A")[1] == 3          # buffer circolare da 3
    assert b.average(2, "B")[1] == 3 and b.average(2, "A")[1] == 0
    assert b.average(3, "A")[1] == 2          # l'ultimo record di ch3 non valido
    on_disk = np.load(Path(d) / "buf.npy", mmap_mode="r")
    assert on_disk.shape == (3, 3, n) and on_disk.dtype == np.int8
    b.resize(5)
    assert b.count == 3 and b.average(1, "A")[1] == 3
    b.resize(2)
    assert b.count == 2
    P1, k = b.average(1, "A")
    sd = np.std(np.arange(-20, 21)) * 1e-3
    print(f"buffer: PSD media uniforme {P1.mean():.3e}, attesa {2*sd**2/fs:.3e}")
    assert abs(P1.mean() / (2 * sd ** 2 / fs) - 1) < 0.05

# 5) scala automatica (sequenza 1-2-5, >= 1.3 sigma/div, isteresi)
assert noise.scale_for(0.020) == 0.05
assert noise.scale_for(0.020, current=0.05) == 0.05
assert noise.scale_for(0.020, current=0.02) == 0.05           # troppo stretta
assert noise.scale_for(0.008, current=0.05) == 0.02           # troppo larga
assert noise.scale_for(0.008, current=0.02) == 0.02
assert noise.scale_for(0.005, current=0.01, clip=True) == 0.02
print("tutti i test superati")
