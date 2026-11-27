"""Test di squidctl.vphi su curve sintetiche con soluzione nota (nessun hardware)."""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from squidctl.vphi import analyze  # noqa: E402


def synth(A=0.2, period_uA=44.0, pp_uA=150.0, f=22.13, n=2000, T=0.064, phase=0.0,
          noise=0.0, seed=0):
    """Rampa triangolare (monitor 1 Vpp) e V = A sin(2 pi Phi/Phi0 + phase) come lo scope."""
    t = np.linspace(-T / 2, T / 2, n, endpoint=False)
    x = 2 * np.abs(((t * f + 0.25) % 1.0) - 0.5) - 0.5     # triangolare +-0.5, salita a t=0
    phi = x * pp_uA / period_uA
    v = A * np.sin(2 * np.pi * phi + phase)
    rng = np.random.default_rng(seed)
    return t, v + noise * rng.normal(size=n), x + 0.002 * rng.normal(size=n)


def test_slope_at_wp():
    A = 0.2
    t, v, r = synth(A=A)
    a = analyze(t, v, r, pp_uA=150.0)
    exact = 2 * np.pi * A                          # dV/dPhi a Phi=0 [V/Phi0]
    # la finestra finita (+-0.035 Phi0) riduce la pendenza di ~ (2 pi 0.035)^2/6 = 0.8 %
    assert abs(a["VPhi_V_per_Phi0"] / exact - 1) < 0.02, (a["VPhi_V_per_Phi0"], exact)
    assert abs(a["period_uA"] / 44.0 - 1) < 0.01, a["period_uA"]
    assert abs(a["V_wp"]) < 0.01
    print(f"VPhi {a['VPhi_V_per_Phi0']:.4f} (esatto {exact:.4f}), Phi0 {a['period_uA']:.2f} uA")


def test_offset_wp_and_noise():
    """WP spostato di 1/8 di periodo: VPhi = 2 pi A cos(pi/4), con rumore."""
    A = 0.2
    t, v, r = synth(A=A, phase=np.pi / 4, noise=0.01, seed=3)
    a = analyze(t, v, r, pp_uA=150.0)
    exact = 2 * np.pi * A * np.cos(np.pi / 4)
    pull = (a["VPhi_V_per_Phi0"] - exact) / a["VPhi_err"]
    # errore statistico atteso ~ sigma / sqrt(sum dx^2) ~ 0.09 V/Phi0: si controlla il pull
    assert abs(pull) < 3, (a["VPhi_V_per_Phi0"], a["VPhi_err"], exact)
    assert abs(a["V_wp"] - A * np.sin(np.pi / 4)) < 0.01
    print(f"VPhi {a['VPhi_V_per_Phi0']:.3f}±{a['VPhi_err']:.3f} (esatto {exact:.3f}, pull {pull:+.1f})")


def test_pull_distribution():
    """Su 200 realizzazioni del rumore il pull deve avere media ~0 e larghezza ~1."""
    A = 0.2
    exact = 2 * np.pi * A * np.cos(np.pi / 4)
    pulls = []
    for seed in range(200):
        t, v, r = synth(A=A, phase=np.pi / 4, noise=0.01, seed=seed)
        a = analyze(t, v, r, pp_uA=150.0)
        pulls.append((a["VPhi_V_per_Phi0"] - exact) / a["VPhi_err"])
    m, sd = float(np.mean(pulls)), float(np.std(pulls))
    print(f"pull: media {m:+.2f}, dev. std {sd:.2f} (200 toy)")
    assert abs(m) < 0.3 and 0.7 < sd < 1.4, (m, sd)


if __name__ == "__main__":
    test_slope_at_wp()
    test_offset_wp_and_noise()
    test_pull_distribution()
