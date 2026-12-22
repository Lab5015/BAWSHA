#!/usr/bin/env bash
# Server web del monitor BAW (webapp/server.py): uno solo per tutti, legge la cache condivisa.
#
#   ./web_server.sh start [--port 8050]    in background (nohup): sopravvive alla chiusura del terminale
#   ./web_server.sh stop                   ferma il server (SIGTERM)
#   ./web_server.sh restart [--port 8050]  dopo una modifica del codice
#   ./web_server.sh status                 attivo? indirizzo, ultime righe del log
#   ./web_server.sh log                    segue il log (Ctrl+C per uscire)
#
# Ascolta solo su localhost (porta 8050): si apre con il port forwarding di VS Code (scheda Ports)
# o con  ssh -L 8050:localhost:8050 <utente>@<questa macchina>,  poi http://localhost:8050 .
# Log (server.log) e pid (server.pid) stanno in $BAW_CACHE_DIR (default ~/.cache/baw_monitor).
# Variabili d'ambiente: PYTHON (default /home/installs/bawenv/bin/python), BAW_GW_DIR, BAW_CACHE_DIR,
# BAW_MODE_TABLE, BAW_SQUID_TABLE (vedi bawmon/settings.py).

set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="${PYTHON:-/home/installs/bawenv/bin/python}"
CACHE="${BAW_CACHE_DIR:-$HOME/.cache/baw_monitor}"
PIDFILE="$CACHE/server.pid"
LOGFILE="$CACHE/server.log"
# la libreria BAWSHA del clone (src/) prima della copia installata in bawenv
export PYTHONPATH="$(cd "$DIR/../src" && pwd):$DIR${PYTHONPATH:+:$PYTHONPATH}"

cmd="${1:-status}"
shift || true

running_pid() {
    [[ -f "$PIDFILE" ]] || return 1
    local pid; pid="$(cat "$PIDFILE")"
    if kill -0 "$pid" 2>/dev/null && tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -q "webapp.server"; then
        echo "$pid"; return 0
    fi
    return 1
}

start() {
    if pid="$(running_pid)"; then echo "server gia' attivo (pid $pid)"; exit 0; fi
    [[ -x "$PYTHON" ]] || { echo "python non trovato: $PYTHON (imposta PYTHON=...)" >&2; exit 1; }
    mkdir -p "$CACHE"
    cd "$DIR"
    nohup nice -n 5 "$PYTHON" -m webapp.server "$@" >> "$LOGFILE" 2>&1 &
    local pid=$!
    sleep 3
    if kill -0 "$pid" 2>/dev/null; then
        echo "$pid" > "$PIDFILE"
        echo "server attivo (pid $pid): $(grep 'BAW monitor:' "$LOGFILE" | tail -n 1)"
    else
        echo "il server si e' chiuso subito; ultime righe di $LOGFILE:" >&2
        tail -n 20 "$LOGFILE" >&2; exit 1
    fi
}

stop() {
    if ! pid="$(running_pid)"; then echo "server non attivo"; return 0; fi
    echo "fermo il server (pid $pid)…"
    kill -TERM "$pid"
    for _ in $(seq 1 20); do
        kill -0 "$pid" 2>/dev/null || { echo "fermato"; rm -f "$PIDFILE"; return 0; }
        sleep 0.5
    done
    echo "il server non si e' fermato in 10 s: riprova o kill -9 $pid" >&2; exit 1
}

case "$cmd" in
    start) start "$@" ;;
    stop) stop ;;
    restart) stop; start "$@" ;;
    status)
        if pid="$(running_pid)"; then echo "server attivo (pid $pid)"; else echo "server non attivo"; fi
        [[ -f "$LOGFILE" ]] && { echo "--- $LOGFILE"; grep 'BAW monitor:' "$LOGFILE" | tail -n 1; tail -n 5 "$LOGFILE"; }
        ;;
    log) tail -n 50 -f "$LOGFILE" ;;
    *) echo "uso: $0 [start|stop|restart|status|log] [--port N]" >&2; exit 2 ;;
esac
