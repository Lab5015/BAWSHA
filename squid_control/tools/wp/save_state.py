"""
Salva in JSON la configurazione dei tre canali (parametri decodificati e dump z8 completo) e le
sensibilita' V-Phi misurate nello stato attuale.

    python tools/wp/save_state.py                 # data/squid_state_<data_ora>.json
    python tools/wp/save_state.py --no-vphi       # solo configurazione, nessuna scrittura

VPhi si misura solo sui canali con il generatore 1 acceso, triangolare, su Phib: per ciascuno il
monitor (uscita unica su CH4) viene spostato su quel canale, si media l'analisi V-Phi del server
su --nfr record e alla fine la cifra v4 (generatori e monitor) di ogni canale viene riscritta
com'era. Il server all'avvio legge l'ultimo squid_state_*.json per convertire la PSD in flusso.
"""
import argparse
import datetime
import json

import numpy as np

from wslib import DATA, V4_POS, Client, Session


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", nargs="?", default=None)
    ap.add_argument("--nfr", type=int, default=8, help="record mediati per canale")
    ap.add_argument("--no-vphi", action="store_true", help="non misurare VPhi (nessuna scrittura)")
    a = ap.parse_args()
    out = a.out or DATA / f"squid_state_{datetime.datetime.now():%Y-%m-%d_%H%M}.json"
    cl = Client()
    info = cl.info()
    scope = cl.cmd({"cmd": "scope_settings"})
    st0 = {c: cl.status(c) for c in (1, 2, 3)}
    res = {"created": datetime.datetime.now().isoformat(timespec="seconds"),
           "description": "Configurazione XXF-1 (3 canali) e sensibilita' V-Phi nel punto di lavoro attuale",
           "notes": ["V-Phi: generatore 1 triangolare su Phib, monitor su CH4, analisi squidctl.vphi del server "
                     f"(media e deviazione standard su {a.nfr} record).",
                     "VPhi_open_V_per_Phi0: uscita a vuoto (1 MOhm); VPhi_50ohm_V_per_Phi0: su 50 Ohm (= a vuoto / 2).",
                     "WP = centro della rampa = Phib in continua; max_slope = pendenza massima entro +-0.5 Phi0 dal WP.",
                     "sensitivity = null: generatore 1 spento o non su Phib, VPhi non misurato."],
           "electronics_port": info.get("elec"),
           "scope": {k: v for k, v in scope.items() if k not in ("type", "id", "ok")},
           "scope_corr50": info.get("corr50"), "vphi_fit_halfwidth_Phi0": info.get("vphi_hw"), "channels": {}}
    todo = [c for c in (1, 2, 3) if not a.no_vphi and st0[c]["params"]["gen1_on"]
            and st0[c]["params"]["gen1"]["source"] == "Phib" and st0[c]["params"]["gen1"]["wave"] == "triangle"]
    sens = {}
    if todo:
        with Session(cl):
            try:
                for c in todo:
                    if not st0[c]["params"]["gen_monitor_on"] or sum(st0[k]["params"]["gen_monitor_on"] for k in st0) != 1:
                        cl.set(c, "gen_enable", {"g1": True, "g2": st0[c]["params"]["gen2_on"], "monitor": True})
                    cl.pending.clear()
                    vs = []
                    for m in cl.frames(a.nfr * 3, skip=2):
                        v = m.get("vphi")
                        if v and v.get("ch") == c and "error" not in v:
                            vs.append(v)
                        if len(vs) == a.nfr:
                            break
                    if not vs:
                        print(f"ch{c}: analisi V-Phi non riuscita")
                        continue

                    def ms(k):
                        x = np.array([v[k] for v in vs])
                        return [float(x.mean()), float(x.std(ddof=1)) if len(x) > 1 else 0.0]
                    sens[c] = {"n_frames": len(vs), "gen1_pp_uA": vs[0]["pp_uA"],
                               "VPhi_open_V_per_Phi0": ms("VPhi_V_per_Phi0"), "VPhi_50ohm_V_per_Phi0": ms("VPhi_50ohm"),
                               "VPhi_open_V_per_uA": ms("VPhi_V_per_uA"), "period_uA_per_Phi0": ms("period_uA"),
                               "V_wp_open_V": ms("V_wp"), "max_slope_open_V_per_Phi0": ms("max_slope_V_per_Phi0"),
                               "max_slope_at_Phi0": ms("max_slope_at_Phi0"), "fit_rms_open_V": ms("fit_rms_V"),
                               "format": "[media, deviazione standard]"}
                    s = sens[c]
                    print(f"ch{c}: VPhi {s['VPhi_open_V_per_Phi0'][0]:.2f}+-{s['VPhi_open_V_per_Phi0'][1]:.2f} V/Phi0 a vuoto"
                          f" ({s['VPhi_50ohm_V_per_Phi0'][0]:.2f} su 50 Ohm), periodo {s['period_uA_per_Phi0'][0]:.2f} uA,"
                          f" V(WP) {s['V_wp_open_V'][0]*1e3:+.0f} mV", flush=True)
            finally:
                # generatori e monitor esattamente come all'inizio, su tutti i canali
                for c in (1, 2, 3):
                    d0 = st0[c]["dump"]
                    if cl.status(c)["dump"][V4_POS] != d0[V4_POS]:
                        cl.set_v4(c, d0[V4_POS])
                same = all(cl.status(c)["dump"] == st0[c]["dump"] for c in (1, 2, 3))
                print("dump finali uguali agli iniziali:", same, flush=True)
    for c in (1, 2, 3):
        res["channels"][str(c)] = {"params": st0[c]["params"], "dump": st0[c]["dump"],
                                   "adc": st0[c].get("adc"), "sensitivity": sens.get(c)}
    with open(out, "w") as f:
        json.dump(res, f, indent=1)
    print("salvato", out)


if __name__ == "__main__":
    main()
