"""
Imposta un punto di lavoro sul canale e lo rifinisce (generatore 1 su Phib, monitor sul canale):

1. scrive I e Ib (e Vb, se dato);
2. sposta Phib finche' la pendenza massima in salita cade al WP (centro della rampa):
   dPhib = posizione della pendenza massima [Phi0] x periodo [uA/Phi0];
3. corregge Vb finche' V(WP) ~ 0 (|V| < 5 mV di linea): Vb ha poco effetto (~0.37 mV/uV di linea)
   e, cambiato di molto, abbassa la pendenza. Meglio portare V vicino a 0 con Ib (~75 mV/uA,
   pendenza quasi costante sul plateau) e lasciare a Vb solo il residuo.

    python tools/wp/wp.py 3 17.5 11.3 --vb 140.37

I valori finali restano scritti. In caso di errore lo script rimette I, Ib, Phib e Vb iniziali.
"""
import argparse
import time

from wslib import Client, Session, measure, require_vphi_setup


def show(tag, m, phib, vb):
    print(f"{tag:10s} Phib {phib:8.3f} Vb {vb:7.2f} | salita max {m['up']:.2f}+-{m['up_sd']:.2f} @ {m['up_at']:+.3f} Phi0,"
          f" V {m['up_V']*1e3:+6.1f} mV | VPhi(WP) {m['VPhi']:.2f}, V(WP) {m['Vwp']*1e3:+6.1f} mV, T {m['T']:.2f} uA", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ch", type=int)
    ap.add_argument("I", type=float, help="I (bias del sensore) [uA]")
    ap.add_argument("Ib", type=float, help="Ib (bias dell'array) [uA]")
    ap.add_argument("--vb", type=float, default=None, help="Vb iniziale [uV] (default: quello attuale)")
    ap.add_argument("--tol-phi", type=float, default=0.01, help="tolleranza sulla posizione [Phi0]")
    ap.add_argument("--tol-v", type=float, default=0.005, help="tolleranza su V(WP) [V di linea, carico 50 ohm]")
    a = ap.parse_args()
    cl = Client()
    st = cl.status(a.ch)
    d0, p0 = st["dump"], st["params"]
    require_vphi_setup(p0, a.ch)
    pp = p0["gen1"]["amp_pp"]
    print(f"ch{a.ch} iniziale: I {p0['I_uA']} Ib {p0['Ib_uA']} Phib {p0['Phib_uA']} Vb {p0['Vb_uV']}", flush=True)
    ok = False
    with Session(cl):
        try:
            cl.set(a.ch, "I", a.I)
            cl.set(a.ch, "Ib", a.Ib)
            phib, vb, sgn = p0["Phib_uA"], p0["Vb_uV"], +1
            if a.vb is not None:
                vb = a.vb
                cl.set(a.ch, "Vb", vb)
            time.sleep(0.3)
            m = measure(cl, a.ch, pp)
            show("I, Ib", m, phib, vb)
            for it in range(6):
                dphi = m["up_at"]
                if abs(dphi) <= a.tol_phi and abs(m["Vwp"]) <= a.tol_v:
                    break
                if abs(dphi) > a.tol_phi:
                    new = phib + sgn * dphi * m["T"]
                    cl.set(a.ch, "Phib", round(new, 3))
                    time.sleep(0.3)
                    m2 = measure(cl, a.ch, pp)
                    if it == 0 and abs(dphi) > 0.03 and abs(m2["up_at"]) > abs(dphi):
                        # segno opposto (non e' mai successo sui tre canali, ma non e' garantito)
                        sgn = -1
                        new = phib - dphi * m["T"]
                        cl.set(a.ch, "Phib", round(new, 3))
                        time.sleep(0.3)
                        m2 = measure(cl, a.ch, pp)
                    phib, m = new, m2
                    show(f"Phib {it}", m, phib, vb)
                if abs(m["Vwp"]) > a.tol_v:
                    vb = vb + m["Vwp"] / 1000 * 1e6     # piu' Vb abbassa l'uscita (passo con 1 mV/uV)
                    cl.set(a.ch, "Vb", round(vb, 2))
                    time.sleep(0.3)
                    m = measure(cl, a.ch, pp)
                    show(f"Vb {it}", m, phib, vb)
            m = measure(cl, a.ch, pp)
            show("finale", m, phib, vb)
            ok = True
        finally:
            if not ok:
                print("errore: ripristino dei valori iniziali", flush=True)
                for par, k in (("I", "I_uA"), ("Ib", "Ib_uA"), ("Phib", "Phib_uA"), ("Vb", "Vb_uV")):
                    cl.set(a.ch, par, p0[k])
                print("dump uguale all'iniziale:", cl.status(a.ch)["dump"] == d0)
    p = cl.status(a.ch)["params"]
    print(f"ch{a.ch} ora: I {p['I_uA']} Ib {p['Ib_uA']} Phib {p['Phib_uA']} Vb {p['Vb_uV']}")


if __name__ == "__main__":
    main()
