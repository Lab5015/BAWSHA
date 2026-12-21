"""
Misure standard degli SQUID salvate nella cartella del run, sempre nello stesso formato.

    python tools/misura.py vphi  --nota "controllo dopo il ricollegamento"
    python tools/misura.py noise --nota "..."
    python tools/misura.py tutto --nota "..."           # prima V-Phi, poi rumore
    python tools/misura.py vphi --ch 2 --run Run12

Dove salva (RUN = /bauscia-nas/data/runs/<run>, di default il RunN piu' recente):

    RUN/squids/working_points/<data>_<ora>_vphi/    stato.json, ch<c>.npz, risultati.json
    RUN/squids/working_points/working_points.csv    una riga per canale per misura
    RUN/squids/noise/<data>_<ora>_noise/            stato.json, psd.npz, risultati.json
    RUN/squids/noise/noise.csv                      una riga per canale per misura
    RUN/LOGBOOK.md                                  una riga per misura (il resto si scrive a mano)

stato.json contiene il dump completo e i parametri decodificati dei tre canali, le impostazioni
dell'oscilloscopio, la versione del codice e la nota. Tutte le tensioni (tracce, VPhi, rumore) sono
quelle sulla linea verso la RFSoC (carico 50 ohm), come le mostra il server. Il ÷2 lo decide il server
dal modo e dalla presenza del tee (regola decisa il 10/12/2026); qui si dice al server se c'e' il tee e
si controlla il ÷2 dopo il cambio di modo:
  con il tee (default): V-Phi con ÷2 ACCESO (la rampa e' a ~100 Hz, dove la RFSoC, accoppiata in AC,
                        non carica la linea: la lettura e' a vuoto); rumore con ÷2 SPENTO (ai MHz la
                        RFSoC e' un carico da 50 ohm e la lettura sul tee e' gia' la tensione di linea);
  --senza-tee:          oscilloscopio da solo a 1 MOhm, ÷2 acceso per entrambe.
--cartella DIR salva in DIR/working_points e DIR/noise (con i loro CSV) invece che in RUN/squids;
--no-logbook non scrive righe nel LOGBOOK (per le misure dentro una procedura che ha il suo log).

V-Phi: per ogni canale si accende il generatore 1 (su Phib, triangolare, come e' configurato) con il
monitor, si mediano --nfr record e poi la cifra v4 (generatori e monitor) viene riscritta com'era
letta all'inizio. Armamento, acquisizione e modo del server tornano come erano.
Rumore: modo rumore del server, si aspetta che il buffer contenga solo record nuovi; il flusso si
calcola con il VPhi misurato nella stessa chiamata (tutto) o con quello che ha il server.

Il server (webui/server.py) deve essere attivo: e' l'unico programma che usa seriale e oscilloscopio.
"""
import argparse
import csv
import datetime
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent / "wp"))
from wslib import DATA, ROOT, V4_POS, Client, measure  # noqa: E402

RUNS = Path("/bauscia-nas/data/runs")
BANDS = [(1e3, 1e4), (1e4, 1e5), (1e5, 1e6), (1e6, 1e7), (1e7, 5e7)]
BAND_NAMES = ["1k-10k", "10k-100k", "100k-1M", "1M-10M", "10M-50M"]
WP_KEYS = ["mode", "I_uA", "I_range", "Ib_uA", "Phib_uA", "Vb_uV", "PhiX_disconnected"]


# ------------------------------------------------------------------ comuni
def latest_run():
    runs = [p for p in RUNS.glob("Run*") if re.fullmatch(r"Run\d+", p.name) and p.is_dir()]
    if not runs:
        raise SystemExit(f"nessuna cartella RunN in {RUNS}")
    return max(runs, key=lambda p: int(p.name[3:]))


def code_version():
    def git(*a):
        return subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True).stdout.strip()
    return {"commit": git("rev-parse", "--short", "HEAD"), "modifiche_locali": bool(git("status", "--porcelain"))}


def snapshot(cl, args, kind):
    st = {str(c): {k: v for k, v in cl.status(c).items() if k not in ("type", "id")} for c in (1, 2, 3)}
    info = {k: v for k, v in cl.info().items() if k not in ("type", "id", "ok")}
    try:
        scope = {k: v for k, v in cl.cmd({"cmd": "scope_settings"}).items() if k not in ("type", "id", "ok")}
    except RuntimeError as e:
        scope = {"errore": str(e)}
    return {"tipo": kind, "creato": datetime.datetime.now().isoformat(timespec="seconds"),
            "nota": args.nota, "comando": " ".join(sys.argv), "codice": code_version(),
            "server": info, "oscilloscopio": scope, "canali": st,
            "convenzioni": "tensioni di linea (carico 50 ohm verso la RFSoC); "
                           + ("oscilloscopio senza tee, lettura a 1 MOhm divisa per 2" if args.senza_tee
                              else ("oscilloscopio sul tee, V-Phi a ~100 Hz: lettura a vuoto divisa per 2"
                                    if kind == "vphi" else "oscilloscopio sul tee, rumore: lettura diretta"))
                           + f" (÷2 {'acceso' if div2_atteso(kind, args) else 'spento'})"}


def div2_atteso(kind, args):
    """Regola del ÷2: V-Phi sempre acceso; rumore spento con il tee, acceso senza."""
    return args.senza_tee or kind == "vphi"


def set_tee(cl, args):
    """Dice al server se l'oscilloscopio e' sul tee: il ÷2 lo ricava il server dal modo."""
    cl.cmd({"cmd": "tee", "on": not args.senza_tee})


def check_div2(cl, kind, args):
    """Da chiamare dopo il cambio di modo: il ÷2 del server deve seguire la regola."""
    on = div2_atteso(kind, args)
    if bool(cl.info().get("corr50")) != on:
        raise SystemExit(f"il server ha il ÷2 {'spento' if on else 'acceso'}, per {kind} serve "
                         f"{'acceso' if on else 'spento'}")
    print(f"÷2 {'acceso' if on else 'spento'} per {kind}", flush=True)


def new_dir(base, kind, t0):
    d = base / f"{t0:%Y-%m-%d_%H%M}_{kind}"
    i = 2
    while d.exists():
        d = base / f"{t0:%Y-%m-%d_%H%M}_{kind}_{i}"
        i += 1
    d.mkdir(parents=True)
    return d


def append_csv(path, rows):
    """Accoda righe seguendo l'ordine di colonne dell'header gia' nel file (se c'e')."""
    new = not path.exists()
    fields = list(rows[0])
    if not new:
        with open(path, newline="") as f:
            head = next(csv.reader(f), [])
        if sorted(head) != sorted(fields):
            raise SystemExit(f"{path}: colonne diverse da quelle attese, non scrivo")
        fields = head
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerows(rows)


def logbook(run, t0, text):
    """Aggiunge una riga al LOGBOOK.md del run, sotto l'intestazione del giorno."""
    lb = run / "LOGBOOK.md"
    day = f"## {t0:%Y-%m-%d}"
    old = lb.read_text() if lb.exists() else ""
    with open(lb, "a") as f:
        if not old:
            f.write(f"# Logbook {run.name}\n")
        elif not old.endswith("\n"):  # ultima riga scritta a mano senza a capo: non attaccarsi
            f.write("\n")
        heads = [ln for ln in old.splitlines() if ln.startswith("## ")]
        if not heads or heads[-1].strip() != day:
            f.write(f"\n{day}\n\n")
        f.write(f"- **{t0:%H:%M}** {text}\n")


def fmt(x, nd=2):
    return "" if x is None else f"{x:.{nd}f}"


# ------------------------------------------------------------------ V-Phi
def run_vphi(cl, args, run, t0):
    set_tee(cl, args)
    out = new_dir(args.sq / "working_points", "vphi", t0)
    stato = snapshot(cl, args, "vphi")
    (out / "stato.json").write_text(json.dumps(stato, indent=1))
    i0 = cl.info()
    armed0, run0, mode0 = i0["armed"], i0["running"], i0.get("mode", "vphi")
    v4_0 = {c: stato["canali"][str(c)]["dump"][V4_POS] for c in args.ch}
    res, ripristino = {}, {}
    try:
        if mode0 != "vphi":
            cl.cmd({"cmd": "noise_cfg", "on": False})
        check_div2(cl, "vphi", args)
        cl.cmd({"cmd": "run", "on": True})
        cl.cmd({"cmd": "arm", "on": True})
        for c in args.ch:
            try:
                cl.set(c, "gen_enable", {"g1": True, "g2": False, "monitor": True})
                p = cl.status(c)["params"]
                g = p["gen1"]
                if g["source"] != "Phib" or g["wave"] != "triangle":
                    raise RuntimeError(f"ch{c}: generatore 1 non triangolare su Phib ({g['source']}, {g['wave']})")
                m = measure(cl, c, g["amp_pp"], n=args.nfr)
                fr = cl.frames(1)[0]
                np.savez(out / f"ch{c}.npz", t=np.array(fr["t"]), v=np.array(fr[f"CH{c}"]),
                         ramp=np.array(fr["CH4"]), pp_uA=g["amp_pp"])
                res[c] = {"misura": m, "gen1_pp_uA": g["amp_pp"]}
            except Exception as e:  # noqa: BLE001
                res[c] = {"errore": repr(e)}
                print(f"ch{c}: ERRORE {e!r}", flush=True)
            finally:
                cl.set_v4(c, v4_0[c])
                now = cl.status(c)["dump"][V4_POS]
                ripristino[c] = now == v4_0[c]
                print(f"ch{c}: generatori ripristinati a v4={now} (iniziale {v4_0[c]}) "
                      f"{'OK' if ripristino[c] else 'DIVERSO!'}", flush=True)
    finally:
        cl.cmd({"cmd": "arm", "on": armed0})
        cl.cmd({"cmd": "run", "on": run0})
        if mode0 != "vphi":
            cl.cmd({"cmd": "noise_cfg", "on": True})

    rows, summary = [], []
    for c in args.ch:
        p = stato["canali"][str(c)]["params"]
        m = res[c].get("misura")
        rows.append({"misura": out.name, "data_ora": stato["creato"], "canale": c,
                     "VPhi_V_per_Phi0": fmt(m and m["VPhi"], 3),
                     **{k: p[k] for k in WP_KEYS}, "periodo_uA": fmt(m and m["T"], 2),
                     "V_wp_mV": fmt(m and m["Vwp"] * 1e3, 1), "pp_mV": fmt(m and m["pp"] * 1e3, 0),
                     "pend_salita": fmt(m and m["up"], 2), "pos_salita_Phi0": fmt(m and m["up_at"], 3),
                     "pend_discesa": fmt(m and m["dn"], 2), "pos_discesa_Phi0": fmt(m and m["dn_at"], 3),
                     "n_record": m["n"] if m else 0, "gen1_pp_uA": res[c].get("gen1_pp_uA", ""),
                     "nota": args.nota})
        summary.append(f"ch{c} {m['VPhi']:.2f}" if m else f"ch{c} ERRORE")
    (out / "risultati.json").write_text(json.dumps(
        {"risultati": {str(c): r for c, r in res.items()}, "generatori_ripristinati": ripristino,
         "unita": "VPhi e pendenze V/Phi0 di linea (carico 50 ohm); periodo uA di Phib per Phi0; tensioni V; posizioni Phi0 dal WP"},
        indent=1))
    append_csv(args.sq / "working_points" / "working_points.csv", rows)
    text = (f"🟣 [squids] V-Φ, VΦ [V/Φ0]: {', '.join(summary)} → `squids/working_points/{out.name}`"
            + (f". {args.nota}" if args.nota else ""))
    if not args.no_logbook:
        logbook(run, t0, text)
    print(f"\nsalvato in {out}")
    for r in rows:
        print(f"  ch{r['canale']}: VPhi {r['VPhi_V_per_Phi0']}  periodo {r['periodo_uA']} uA  "
              f"V_wp {r['V_wp_mV']} mV  pp {r['pp_mV']} mV")
    return {c: res[c]["misura"]["VPhi"] for c in args.ch if res[c].get("misura")}


# ------------------------------------------------------------------ rumore
def run_noise(cl, args, run, t0, vphi_now=None):
    set_tee(cl, args)
    out = new_dir(args.sq / "noise", "noise", t0)
    stato = snapshot(cl, args, "noise")
    (out / "stato.json").write_text(json.dumps(stato, indent=1))
    i0 = cl.info()
    mode0, run0 = i0.get("mode", "vphi"), i0["running"]
    last, n_new, tstart = None, 0, time.time()
    try:
        cl.cmd({"cmd": "noise_cfg", "on": True, "nwin": args.nwin})
        check_div2(cl, "noise", args)
        cl.cmd({"cmd": "run", "on": True})   # fuori dalle misure il server non interroga l'oscilloscopio
        cl.pending.clear()
        while time.time() - tstart < 30 + 30 * args.nwin:
            m = cl.nxt(lambda r: r.get("type") in ("noise", "error"), timeout=120)
            if m["type"] == "error":
                print("  errore dal server:", m.get("msg"), flush=True)
                continue
            last, n_new = m, n_new + 1
            ks = {c: d["n_rec"] for c, d in m["ch"].items()}
            print(f"  {time.time() - tstart:4.0f} s  record {ks} su {m['n_rec_target']}", flush=True)
            # il buffer e' circolare: dopo n_rec_target record nuovi non ne resta nessuno vecchio
            if n_new >= m["n_rec_target"] and all(k >= m["n_rec_target"] for k in ks.values()):
                break
        else:
            print("  ATTENZIONE: tempo scaduto, media su meno record del previsto", flush=True)
    finally:
        cl.cmd({"cmd": "run", "on": run0})
        cl.cmd({"cmd": "noise_cfg", "on": mode0 == "noise"})
    if last is None:
        raise SystemExit("nessun record di rumore ricevuto")

    f = np.array(last["f"])
    psd, res, rows, summary = {}, {}, [], []
    for c in sorted(last["ch"], key=int):
        d = last["ch"][c]
        p = stato["canali"][c]["params"]
        P = np.array(d["psd"]) if d["psd"] is not None else None
        psd[f"CH{c}"] = P
        if vphi_now and int(c) in vphi_now:
            VPhi, src = vphi_now[int(c)], "V-Phi misurato nella stessa chiamata"
        elif d.get("vphi"):
            VPhi, src = d["vphi"]["VPhi"], f"server: {d['vphi']['source']} (wp_match {d['vphi']['wp_match']})"
        else:
            VPhi, src = None, "nessuno"
        bands = {}
        for (lo, hi), name in zip(BANDS, BAND_NAMES):
            s = np.sqrt(P[(f >= lo) & (f < hi)]) if P is not None else np.array([])
            v = float(np.median(s)) if s.size else None
            bands[name] = {"nV_rtHz": v and v * 1e9, "uPhi0_rtHz": (v / VPhi * 1e6) if (v and VPhi) else None}
        res[c] = {"std_V": d["std"], "scala_V_div": d["scale"], "clip": d["clip"], "gen_on": d["gen_on"],
                  "n_record": d["n_rec"], "VPhi_usato": VPhi, "fonte_VPhi": src, "bande_mediana": bands}
        rows.append({"misura": out.name, "data_ora": stato["creato"], "canale": int(c),
                     "uPhi0_10k-100k": fmt(bands["10k-100k"]["uPhi0_rtHz"], 2), "VPhi_usato": fmt(VPhi, 3),
                     **{k: p[k] for k in WP_KEYS}, "gen_on": d["gen_on"],
                     "sigma_mV": fmt(d["std"] * 1e3, 1), "fonte_VPhi": src,
                     **{f"uPhi0_{n}": fmt(bands[n]["uPhi0_rtHz"], 2) for n in BAND_NAMES if n != "10k-100k"},
                     **{f"nV_{n}": fmt(bands[n]["nV_rtHz"], 0) for n in BAND_NAMES},
                     "n_record": d["n_rec"], "nota": args.nota})
        b = bands["10k-100k"]["uPhi0_rtHz"]
        summary.append(f"ch{c} {b:.2f}" if b else f"ch{c} {bands['10k-100k']['nV_rtHz'] or 0:.0f} nV")
    np.savez(out / "psd.npz", f=f, **{k: v for k, v in psd.items() if v is not None})
    (out / "risultati.json").write_text(json.dumps(
        {"risultati": res, "fs": last["fs"], "nwin": last["nwin"],
         "unita": "PSD unilatera V^2/Hz di linea (carico 50 ohm) in psd.npz; bande: mediana di sqrt(PSD)"}, indent=1))
    append_csv(args.sq / "noise" / "noise.csv", rows)
    text = (f"🟣 [squids] rumore, 10–100 kHz [µΦ0/√Hz]: {', '.join(summary)} → `squids/noise/{out.name}`"
            + (f". {args.nota}" if args.nota else ""))
    if not args.no_logbook:
        logbook(run, t0, text)
    print(f"\nsalvato in {out}")
    for r in rows:
        print(f"  ch{r['canale']}: sigma {r['sigma_mV']} mV, uPhi0/rtHz "
              + "  ".join(f"{n}: {r['uPhi0_' + n]}" for n in BAND_NAMES))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tipo", choices=["vphi", "noise", "tutto"])
    ap.add_argument("--nota", default="", help="perche' si fa la misura, condizioni (va nel logbook)")
    ap.add_argument("--run", default=None, help="cartella del run in /bauscia-nas/data/runs (default: RunN piu' recente)")
    ap.add_argument("--ch", type=int, nargs="+", default=[1, 2, 3], help="canali per il V-Phi")
    ap.add_argument("--nfr", type=int, default=8, help="record mediati per canale nel V-Phi")
    ap.add_argument("--nwin", type=int, default=20, help="finestre di Welch per la PSD")
    ap.add_argument("--cartella", default=None, help="salva in CARTELLA/working_points e CARTELLA/noise invece che in RUN/squids")
    ap.add_argument("--no-logbook", action="store_true", help="non scrivere righe nel LOGBOOK del run")
    ap.add_argument("--senza-tee", action="store_true", help="oscilloscopio da solo a 1 MOhm: ÷2 acceso anche per il rumore")
    a = ap.parse_args()
    run = RUNS / a.run if a.run else latest_run()
    if not run.is_dir():
        raise SystemExit(f"{run} non esiste")
    a.sq = Path(a.cartella) if a.cartella else run / "squids"
    a.sq.mkdir(parents=True, exist_ok=True)
    print(f"run: {run}  salvo in: {a.sq}")
    cl = Client()
    i = cl.info()
    if not i.get("scope") or not i.get("elec"):
        raise SystemExit(f"server senza oscilloscopio o elettronica: {i.get('scope_err')} {i.get('elec_err')}")
    vphi_now = None
    if a.tipo in ("vphi", "tutto"):
        vphi_now = run_vphi(cl, a, run, datetime.datetime.now())
    if a.tipo in ("noise", "tutto"):
        run_noise(cl, a, run, datetime.datetime.now(), vphi_now)


if __name__ == "__main__":
    main()
