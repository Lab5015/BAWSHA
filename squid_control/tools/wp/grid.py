"""
Griglia I x Ib su un canale (generatore 1 su Phib, monitor sul canale): pendenza massima in
salita della V-Phi complessiva per ogni coppia. Alla fine I e Ib tornano ai valori iniziali.

    python tools/wp/grid.py 2 10,12.5,15,17.5 6,6.5,7,7.5,8

La pendenza massima non dipende da Phib e Vb (si misura su un periodo intero), quindi questi
non vanno regolati punto per punto. Il massimo e' di solito un plateau largo: scegliere il centro
del plateau, non il punto piu' alto (rumore ~0.1 V/Phi0 con 3 record). Poi wp.py.
"""
import argparse
import json
import os
import time

from wslib import DATA, Client, Session, measure, require_vphi_setup


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ch", type=int)
    ap.add_argument("I", help="valori di I [uA], separati da virgole")
    ap.add_argument("Ib", help="valori di Ib [uA], separati da virgole")
    ap.add_argument("--tag", default=None)
    a = ap.parse_args()
    IS = [float(x) for x in a.I.split(",")]
    IBS = [float(x) for x in a.Ib.split(",")]
    cl = Client()
    st = cl.status(a.ch)
    d0, p0 = st["dump"], st["params"]
    require_vphi_setup(p0, a.ch)
    pp = p0["gen1"]["amp_pp"]
    res = []
    with Session(cl):
        try:
            m = measure(cl, a.ch, pp)
            print(f"iniziale I {p0['I_uA']} Ib {p0['Ib_uA']}: salita {m['up']:.2f} discesa {m['dn']:.2f} V/Phi0", flush=True)
            res.append({"I": p0["I_uA"], "Ib": p0["Ib_uA"], **m})
            print("pendenza massima in salita [V/Phi0 di linea]; colonne Ib =", IBS, flush=True)
            for I in IS:
                cl.set(a.ch, "I", I)
                line = f"I {I:5.1f} |"
                for ib in IBS:
                    cl.set(a.ch, "Ib", ib)
                    time.sleep(0.3)
                    m = measure(cl, a.ch, pp)
                    res.append({"I": I, "Ib": ib, **(m or {})})
                    line += f" {m['up']:5.2f}" if m else "   -- "
                print(line, flush=True)
        finally:
            cl.set(a.ch, "I", p0["I_uA"])
            cl.set(a.ch, "Ib", p0["Ib_uA"])
            print("ripristino: dump uguale all'iniziale:", cl.status(a.ch)["dump"] == d0, flush=True)
    stamp = time.strftime("%Y-%m-%d_%H%M%S")
    out = DATA / "wp_scans" / f"{a.tag or f'grid_ch{a.ch}_{stamp}'}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"ch": a.ch, "initial": p0, "nfr": int(os.environ.get("NFR", 3)), "rows": res}, indent=1))
    print("salvato", out)


if __name__ == "__main__":
    main()
