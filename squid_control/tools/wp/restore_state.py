"""
Riporta il punto di lavoro di uno o piu' canali ai valori di un file squid_state_*.json.

    python tools/wp/restore_state.py data/squid_state_2026-11-27_1559.json            # mostra le differenze
    python tools/wp/restore_state.py data/squid_state_2026-11-27_1559.json --ch 2 3 --apply

Senza --apply non scrive nulla. Con --apply scrive (attraverso il server, con verifica sul dump)
I con il suo range, Ib, Vb, Phib, PhiX e PhiX disconnect, poi confronta i campi del punto di
lavoro del dump con quelli del file. Non tocca generatori, Mode palette e modo AMP/FLL: se
differiscono lo segnala.
"""
import argparse
import json
import sys
from pathlib import Path

from wslib import ROOT, Client, Session

sys.path.insert(0, str(ROOT))
from squidctl import xxf1  # noqa: E402

BIAS = (("I_uA", "I"), ("Ib_uA", "Ib"), ("Vb_uV", "Vb"), ("Phib_uA", "Phib"), ("PhiX_uA", "PhiX"))
WP_FIELDS = ("c", "f", "j", "q", "r")              # Ib, Vb, Phib, I, PhiX nel dump
OTHER = ("a", "b", "m", "n0", "n1", "S", "Q", "O")  # interruttori, modo, Mode palette


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("state", type=Path)
    ap.add_argument("--ch", type=int, nargs="+", default=[1, 2, 3])
    ap.add_argument("--apply", action="store_true", help="scrive davvero")
    a = ap.parse_args()
    saved = json.loads(a.state.read_text())["channels"]
    cl = Client()
    todo = {}
    for c in a.ch:
        ps, ds = saved[str(c)]["params"], saved[str(c)]["dump"]
        st = cl.status(c)
        pn, dn = st["params"], st["dump"]
        diff = [(k, par, pn[k], ps[k]) for k, par in BIAS if abs(pn[k] - ps[k]) > 1e-6]
        if pn["I_range"] != ps["I_range"]:
            diff.append(("I_range", "I", pn["I_range"], ps["I_range"]))
        if pn["PhiX_disconnected"] != ps["PhiX_disconnected"]:
            diff.append(("PhiX_disconnected", "PhiX_disconnect", pn["PhiX_disconnected"], ps["PhiX_disconnected"]))
        print(f"ch{c}: " + ("; ".join(f"{k} {x} -> {y}" for k, _, x, y in diff) if diff else "punto di lavoro gia' uguale al file"))
        sn, ss = xxf1.split_dump(dn), xxf1.split_dump(ds)
        other = [k for k in OTHER if sn[k] != ss[k]]
        if other:
            print(f"   attenzione: differiscono anche {other} (modo, interruttori o Mode palette): non li tocco")
        todo[c] = (diff, ps, ds)
    if not a.apply:
        print("nessuna scrittura (aggiungere --apply)")
        return
    with Session(cl):
        for c, (diff, ps, ds) in todo.items():
            if not diff:
                continue
            for k, par, _, y in diff:
                if par == "I":
                    cl.cmd({"cmd": "set", "ch": c, "param": "I", "value": {"uA": ps["I_uA"], "range": ps["I_range"]}})
                elif par == "PhiX_disconnect":
                    cl.set(c, par, bool(y))
                else:
                    cl.set(c, par, y)
            sn, ss = xxf1.split_dump(cl.status(c)["dump"]), xxf1.split_dump(ds)
            bad = [k for k in WP_FIELDS if sn[k] != ss[k]]
            print(f"ch{c}: " + (f"campi diversi dal file dopo la scrittura: {bad}" if bad else "punto di lavoro ripristinato (dump verificato)"))


if __name__ == "__main__":
    main()
