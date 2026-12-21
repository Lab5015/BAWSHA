"""
Scansione di un parametro (Ib, I, Vb o Phib) su un canale, misurando la curva V-Phi complessiva
(generatore 1 su Phib con il monitor acceso sul canale). Alla fine il parametro torna al valore
iniziale e il dump viene confrontato con quello di partenza.

    python tools/wp/scan.py 1 Ib 5:14:0.5          # Ib da 5 a 14 uA a passi di 0.5
    python tools/wp/scan.py 2 I 10,12.5,15,20      # valori espliciti

Per ogni valore: picco-picco, VPhi e V al WP, pendenza massima in salita e in discesa (fit
lineare su +-0.035 Phi0) con posizione e tensione. Risultati in data/wp_scans/<tag>.json.
"""
import argparse
import json
import time

import numpy as np

from wslib import DATA, Client, Session, measure, require_vphi_setup

KEY = {"Ib": "Ib_uA", "Vb": "Vb_uV", "Phib": "Phib_uA", "I": "I_uA"}


def values(s):
    if ":" in s:
        a, b, d = map(float, s.split(":"))
        return [round(x, 6) for x in np.arange(a, b + d / 2, d)]
    return [float(x) for x in s.split(",")]


def row(m):
    if not m:
        return "analisi non riuscita"
    return (f"pp {m['pp']*1e3:6.1f} mV | VPhi(WP) {m['VPhi']:+5.2f} V(WP) {m['Vwp']*1e3:+6.0f} mV"
            f" | salita {m['up']:5.2f} @ {m['up_at']:+.2f} V {m['up_V']*1e3:+5.0f}"
            f" | discesa {m['dn']:5.2f} @ {m['dn_at']:+.2f} | T {m['T']:.1f} uA")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ch", type=int)
    ap.add_argument("param", choices=list(KEY))
    ap.add_argument("values", type=values, help="a:b:passo oppure v1,v2,...")
    ap.add_argument("--tag", default=None)
    a = ap.parse_args()
    cl = Client()
    st = cl.status(a.ch)
    d0, p0 = st["dump"], st["params"]
    require_vphi_setup(p0, a.ch)
    pp, x0 = p0["gen1"]["amp_pp"], p0[KEY[a.param]]
    print(f"ch{a.ch}: Ib {p0['Ib_uA']} Vb {p0['Vb_uV']} Phib {p0['Phib_uA']} I {p0['I_uA']}; {a.param} da {x0}", flush=True)
    res = []
    with Session(cl):
        try:
            for x in [x0] + a.values + [x0]:
                cl.set(a.ch, a.param, x)
                time.sleep(0.3)
                m = measure(cl, a.ch, pp)
                res.append({"x": x, **(m or {})})
                print(f"{a.param} {x:8.3f} | {row(m)}", flush=True)
        finally:
            cl.set(a.ch, a.param, x0)
            print("ripristino: dump uguale all'iniziale:", cl.status(a.ch)["dump"] == d0, flush=True)
    stamp = time.strftime("%Y-%m-%d_%H%M%S")
    out = DATA / "wp_scans" / f"{a.tag or f'scan_ch{a.ch}_{a.param}_{stamp}'}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"ch": a.ch, "param": a.param, "initial": p0, "rows": res}, indent=1))
    print("salvato", out)


if __name__ == "__main__":
    main()
