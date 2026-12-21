"""
Prova di PhiX (flusso dell'array) in continua: V-Phi complessiva con PhiX scollegato, poi
collegato a vari valori, poi di nuovo scollegato. Ripristino del dump completo.

    python tools/wp/phix_scan.py 1 0,30,60,120,-30,-60,-120

Risultato del 27/11/2026 (tutti e tre i canali): il valore di PhiX (-120...+120 uA) non ha
alcun effetto, il solo collegamento sposta l'uscita dell'array e peggiora la curva (ch1: pp da
407 a 155 mV). PhiX va lasciato scollegato.
"""
import argparse
import time

from wslib import Client, Session, measure, require_vphi_setup


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ch", type=int)
    ap.add_argument("values", help="valori di PhiX [uA], separati da virgole")
    a = ap.parse_args()
    vals = [float(x) for x in a.values.split(",")]
    cl = Client()
    st = cl.status(a.ch)
    d0, p0 = st["dump"], st["params"]
    require_vphi_setup(p0, a.ch)
    pp = p0["gen1"]["amp_pp"]

    def meas(label):
        m = measure(cl, a.ch, pp)
        print(f"{label:>18s} | " + (f"pp {m['pp']*1e3:6.1f} mV, salita max {m['up']:.2f} V/Phi0, V(WP) {m['Vwp']*1e3:+6.0f} mV"
                                    if m else "analisi non riuscita"), flush=True)
    with Session(cl):
        try:
            meas("scollegato")
            cl.set(a.ch, "PhiX_disconnect", False)
            for x in vals:
                cl.set(a.ch, "PhiX", x)
                time.sleep(0.5)
                meas(f"PhiX {x:+.1f} uA")
        finally:
            cl.set(a.ch, "PhiX", p0["PhiX_uA"])
            cl.set(a.ch, "PhiX_disconnect", p0["PhiX_disconnected"])
            time.sleep(0.5)
            meas("ripristinato")
            print("dump uguale all'iniziale:", cl.status(a.ch)["dump"] == d0, flush=True)


if __name__ == "__main__":
    main()
