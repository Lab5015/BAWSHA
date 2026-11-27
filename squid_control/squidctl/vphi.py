"""
Analisi della curva V-Phi acquisita con il generatore su Phib (rampa triangolare) e il
monitor MON/BRC sull'oscilloscopio.

Punto di lavoro (WP): il punto della curva al centro della rampa, cioe' al Phib in continua
(a generatore spento lo SQUID sta li'). Come in scripts/acquireVphi.py si usa un solo fronte
di salita della rampa e si fa un fit lineare di V attorno al WP; la pendenza e' VPhi.

Differenze rispetto a find_vphi() di acquireVphi.py:
- l'asse del flusso viene dal tempo (fit lineare della rampa sul fronte), non dalla
  tensione del monitor campionata, che ha un passo di ~1 uA di Phib per bit;
- Phi0 dal periodo della curva (autocorrelazione), non dalla distanza fra i primi due picchi;
- il WP e' il passaggio della rampa per il suo centro ((max+min)/2), non per 0 V.
"""
import numpy as np


def _smooth(y, n):
    """Media mobile centrata su n punti (somme cumulative: O(len(y)) anche per n grandi)."""
    y = np.asarray(y, float)
    n = int(n)
    if n <= 1:
        return y
    h = n // 2
    ypad = np.pad(y, (h, n - 1 - h), mode="edge")
    c = np.concatenate(([0.0], np.cumsum(ypad)))
    return (c[n:] - c[:-n]) / n


def _autocorr(x):
    """Autocorrelazione normalizzata e non distorta (FFT, zero padding).
    Divide per il numero di coppie sovrapposte (N - k): senza questa correzione il picco
    si sposta verso ritardi piu' corti e Phi0 risulta sottostimato (~1 % con 3 periodi)."""
    n = len(x)
    nfft = 1 << int(np.ceil(np.log2(2 * n)))
    f = np.fft.rfft(x, nfft)
    ac = np.fft.irfft(f * np.conj(f), nfft)[:n] / (n - np.arange(n))
    return ac / ac[0]


def analyze(t, v, ramp, pp_uA=None, halfwidth=0.035, smooth=9):
    """
    t, v, ramp: tempo [s], uscita SQUID [V], monitor del generatore [V] (stesso record).
    pp_uA: ampiezza picco-picco della rampa su Phib [uA] (serve solo per le unita' in uA).
    halfwidth: semiampiezza della finestra del fit attorno al WP [Phi0]. 0.035 Phi0 equivale ai
        ~15 punti per lato di acquireVphi.py sui record da 2000 punti della Run10;
        una finestra in punti non va bene con record lunghi (15 punti su 20000 stanno dentro
        un passo dell'ADC e la pendenza diventa quantizzata).

    Ritorna un dizionario con VPhi [V/Phi0] e incertezza, periodo [uA/Phi0], V al WP,
    pendenza massima e sua posizione, indici del fronte e del fit, coefficienti per
    convertire tempo e monitor in flusso. Solleva ValueError se la curva non e' analizzabile.
    """
    t = np.asarray(t, float)
    v = np.asarray(v, float)
    ramp = np.asarray(ramp, float)
    n = len(t)
    rs = _smooth(ramp, smooth)
    rmax, rmin = float(np.max(rs)), float(np.min(rs))
    amp = rmax - rmin
    center = 0.5 * (rmax + rmin)
    if amp <= 0:
        raise ValueError("monitor piatto: rampa assente")
    # passaggi in salita per il centro; scelgo quello piu' vicino al centro del record
    d = rs - center
    up = np.where((d[:-1] < 0) & (d[1:] >= 0))[0]
    dn = np.where((d[:-1] >= 0) & (d[1:] < 0))[0]
    if len(up) == 0:
        raise ValueError("nessun fronte di salita della rampa nel record")
    ic = int(up[np.argmin(np.abs(up - n / 2))])
    # fronte: dal minimo precedente al massimo successivo della rampa
    left = dn[dn < ic]
    right = dn[dn > ic]
    a0 = int(left[-1]) if len(left) else 0
    a1 = int(right[0]) + 1 if len(right) else n
    i0 = a0 + int(np.argmin(rs[a0:ic + 1]))
    i1 = ic + int(np.argmax(rs[ic:a1]))
    # scarto i bordi del fronte (vertici della triangolare arrotondati)
    m = max(2, (i1 - i0) // 40)
    i0, i1 = i0 + m, i1 - m
    if i1 - i0 < 40:
        raise ValueError("fronte di salita troppo corto per il fit")
    seg = slice(i0, i1 + 1)
    # flusso dal tempo: fit lineare della rampa sul fronte
    kr, qr = np.polyfit(t[seg], ramp[seg], 1)
    lin_res = float(np.std(ramp[seg] - (kr * t[seg] + qr)))
    t_wp = (center - qr) / kr
    # periodo in campioni dall'autocorrelazione di V sul fronte (campionamento uniforme)
    vs = v[seg] - np.mean(v[seg])
    ac = _autocorr(vs)
    neg = np.where(ac < 0)[0]
    if len(neg) == 0:
        raise ValueError("meno di un periodo di modulazione sul fronte")
    k0 = int(neg[0])
    if k0 >= len(ac) - 2:
        raise ValueError("meno di un periodo di modulazione sul fronte")
    # picco = massimo del primo lobo positivo dopo il primo lobo negativo (un periodo);
    # oltre, l'autocorrelazione non distorta e' rumorosa (poche coppie sovrapposte)
    pos = np.where(ac[k0:] > 0)[0]
    if len(pos) == 0:
        raise ValueError("meno di un periodo di modulazione sul fronte")
    k1 = k0 + int(pos[0])
    neg2 = np.where(ac[k1:] < 0)[0]
    k2 = k1 + int(neg2[0]) if len(neg2) else len(ac)
    kp = k1 + int(np.argmax(ac[k1:k2]))
    if ac[kp] < 0.3:
        raise ValueError(f"modulazione non periodica sul fronte (autocorrelazione {ac[kp]:.2f})")
    # raffinamento parabolico del picco
    if 0 < kp < len(ac) - 1:
        y0, y1, y2 = ac[kp - 1], ac[kp], ac[kp + 1]
        den = y0 - 2 * y1 + y2
        kp_f = kp + (0.5 * (y0 - y2) / den if den != 0 else 0.0)
    else:
        kp_f = float(kp)
    dt = float(np.mean(np.diff(t[seg])))
    T_period = kp_f * dt                         # s per Phi0 sul fronte
    phi_per_s = 1.0 / T_period                   # Phi0 / s
    phi = (t - t_wp) * phi_per_s                 # flusso [Phi0], 0 al WP (valido sul fronte)
    # fit lineare attorno al WP
    inwin = np.where(np.abs(phi[seg]) <= halfwidth)[0]
    if len(inwin) < 5:
        raise ValueError(f"meno di 5 punti entro +-{halfwidth} Phi0 dal WP")
    f0, f1 = i0 + int(inwin[0]), i0 + int(inwin[-1])
    xf, yf = phi[f0:f1 + 1], v[f0:f1 + 1]
    (slope, icpt), cov = np.polyfit(xf, yf, 1, cov=True)
    res = yf - (slope * xf + icpt)
    # pendenza massima (curva lisciata su ~1/40 di periodo), entro +-0.5 Phi0 dal WP
    w = max(3, int(kp_f / 40) | 1)
    vsm = _smooth(v, w)
    g = np.gradient(vsm[seg], phi[seg])
    ph = phi[seg]
    near = np.abs(ph) <= 0.5
    jmax = int(np.argmax(np.abs(g) * near))
    out = {
        "VPhi_V_per_Phi0": float(slope),
        "VPhi_err": float(np.sqrt(cov[0, 0])),
        "V_wp": float(icpt),
        "fit_rms_V": float(np.std(res)),
        "fit_npt": int(f1 - f0 + 1),
        "fit_halfwidth_Phi0": float(0.5 * (phi[f1] - phi[f0])),
        "max_slope_V_per_Phi0": float(g[jmax]),
        "max_slope_at_Phi0": float(ph[jmax]),
        "seg": [int(i0), int(i1)],
        "fit": [int(f0), int(f1)],
        "t_wp": float(t_wp),
        "phi_per_s": float(phi_per_s),
        "ramp_center_V": center,
        "ramp_pp_V": amp,
        "ramp_lin_rms_V": lin_res,
        "autocorr_peak": float(ac[kp]),
        "n_periods_on_edge": float((i1 - i0) / kp_f),
    }
    # conversione monitor -> flusso (per i punti fuori dal fronte; rumorosa di ~1 lsb)
    phi_per_V = phi_per_s / kr
    out["phi_per_ramp_V"] = float(phi_per_V)
    if pp_uA:
        uA_per_V = pp_uA / amp
        period_uA = uA_per_V / phi_per_V
        out["period_uA"] = float(period_uA)
        out["VPhi_V_per_uA"] = float(slope / period_uA)
    return out
