#!/usr/bin/env bash
# Demone della cache del monitor BAW (bawmon/daemon.py): una sola cache e un solo demone per tutti.
#
#   ./cache_daemon.sh start      in background (nohup): sopravvive alla chiusura del terminale
#   ./cache_daemon.sh stop       ferma il demone (SIGTERM)
#   ./cache_daemon.sh status     attivo? ultime righe del log
#   ./cache_daemon.sh log        segue il log (Ctrl+C per uscire)
#   ./cache_daemon.sh once [--files 191226.gw 201226.gw]   riempie la cache una volta, in primo piano
#
# Le opzioni dopo start/once passano al demone (--days, --interval, --keep-days, --files:
# vedi PYTHONPATH=../src:. python -m bawmon.daemon --help).
# Cache, log (daemon.log) e pid (daemon.pid) stanno in $BAW_CACHE_DIR (default ~/.cache/baw_monitor).
# Variabili d'ambiente: PYTHON (default /home/installs/bawenv/bin/python), BAW_GW_DIR, BAW_CACHE_DIR,
# BAW_MODE_TABLE, BAW_SQUID_TABLE (vedi bawmon/settings.py).

set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="${PYTHON:-/home/installs/bawenv/bin/python}"
CACHE="${BAW_CACHE_DIR:-$HOME/.cache/baw_monitor}"
PIDFILE="$CACHE/daemon.pid"
LOGFILE="$CACHE/daemon.log"
# la libreria BAWSHA del clone (src/) prima della copia installata in bawenv
export PYTHONPATH="$(cd "$DIR/../src" && pwd):$DIR${PYTHONPATH:+:$PYTHONPATH}"

cmd="${1:-status}"
shift || true

running_pid() {
    [[ -f "$PIDFILE" ]] || return 1
    local pid; pid="$(cat "$PIDFILE")"
    if kill -0 "$pid" 2>/dev/null && tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -q "bawmon.daemon"; then
        echo "$pid"; return 0
    fi
    return 1
}

case "$cmd" in
    start)
        if pid="$(running_pid)"; then echo "demone gia' attivo (pid $pid)"; exit 0; fi
        [[ -x "$PYTHON" ]] || { echo "python non trovato: $PYTHON (imposta PYTHON=...)" >&2; exit 1; }
        mkdir -p "$CACHE"
        cd "$DIR"
        nohup "$PYTHON" -m bawmon.daemon "$@" >> "$CACHE/daemon.out" 2>&1 &
        pid=$!
        sleep 3
        if kill -0 "$pid" 2>/dev/null; then
            echo "demone attivo (pid $pid). Log: $LOGFILE"
        else
            echo "il demone si e' chiuso subito; ultime righe di $CACHE/daemon.out:" >&2
            tail -n 20 "$CACHE/daemon.out" >&2; exit 1
        fi
        ;;
    stop)
        if ! pid="$(running_pid)"; then echo "demone non attivo"; exit 0; fi
        echo "fermo il demone (pid $pid)…"
        kill -TERM "$pid"
        for _ in $(seq 1 20); do
            kill -0 "$pid" 2>/dev/null || { echo "fermato"; exit 0; }
            sleep 0.5
        done
        echo "il demone non si e' fermato in 10 s: riprova o kill -9 $pid" >&2; exit 1
        ;;
    status)
        if pid="$(running_pid)"; then echo "demone attivo (pid $pid)"; else echo "demone non attivo"; fi
        [[ -f "$LOGFILE" ]] && { echo "--- $LOGFILE"; tail -n 5 "$LOGFILE"; }
        ;;
    log) tail -n 50 -f "$LOGFILE" ;;
    once)
        cd "$DIR"
        exec "$PYTHON" -m bawmon.daemon --once "$@"
        ;;
    *) echo "uso: $0 [start|stop|status|log|once] [opzioni del demone]" >&2; exit 2 ;;
esac
