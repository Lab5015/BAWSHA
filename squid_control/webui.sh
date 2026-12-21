#!/usr/bin/env bash
# Avvio dell'interfaccia web SQUID WP (webui/server.py) da linea di comando.
#
#   ./webui.sh                  in primo piano (Ctrl+C per fermare)
#   ./webui.sh start            in background: log in data/webui.log, pid in data/webui.pid
#   ./webui.sh stop             ferma il server avviato con start
#   ./webui.sh restart          stop + start
#   ./webui.sh status           server attivo? porta in ascolto?
#   ./webui.sh log              segue il log (Ctrl+C per uscire)
#
# Le opzioni dopo il comando passano al server, ad esempio:
#   ./webui.sh start --port 8766 --serial /dev/ttyUSB1
# (--port, --serial, --scope, --data-dir: vedi python webui/server.py --help)
#
# Il server si ferma con SIGTERM: rimette l'oscilloscopio in acquisizione continua e, se era in
# modo rumore, ripristina le impostazioni V-Phi. Non usare kill -9 se non e' necessario.
#
# Variabili d'ambiente: PYTHON (default /home/installs/bawenv/bin/python).

set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="${PYTHON:-/home/installs/bawenv/bin/python}"
DATA="$DIR/data"
PIDFILE="$DATA/webui.pid"
LOGFILE="$DATA/webui.log"

cmd="${1:-fg}"
case "$cmd" in fg|start|stop|restart|status|log) shift || true ;; -*) cmd=fg ;; *)
    echo "uso: $0 [fg|start|stop|restart|status|log] [opzioni del server]" >&2; exit 2 ;;
esac

# porta: quella passata con --port, altrimenti 8765
PORT=8765
args=("$@")
for ((i = 0; i < ${#args[@]}; i++)); do
    case "${args[i]}" in
        --port) PORT="${args[i+1]:-8765}" ;;
        --port=*) PORT="${args[i]#--port=}" ;;
    esac
done

running_pid() {
    [[ -f "$PIDFILE" ]] || return 1
    local pid; pid="$(cat "$PIDFILE")"
    if kill -0 "$pid" 2>/dev/null && grep -q "webui/server.py" "/proc/$pid/cmdline" 2>/dev/null; then
        echo "$pid"; return 0
    fi
    rm -f "$PIDFILE"; return 1
}

port_busy() { ss -ltn 2>/dev/null | awk '{print $4}' | grep -qE "[:.]$PORT\$"; }

other_instances() {
    # solo processi python con webui/server.py fra gli argomenti (pgrep -f da solo trova anche
    # le shell il cui comando contiene la stringa)
    local pid exe
    for pid in $(pgrep -f "webui/server.py" || true); do
        exe="$(tr '\0' '\n' < "/proc/$pid/cmdline" 2>/dev/null | head -n 1)"
        [[ "$(basename "$exe")" == python* ]] || continue
        tr '\0' '\n' < "/proc/$pid/cmdline" 2>/dev/null | grep -qx "webui/server.py\|.*/webui/server.py" && echo "$pid"
    done
}

check_free() {
    # un solo programma alla volta su seriale e oscilloscopio
    if port_busy; then
        echo "porta $PORT gia' in uso: il server e' gia' attivo? ($0 status)" >&2; exit 1
    fi
    local others; others="$(other_instances)"
    if [[ -n "$others" ]]; then
        echo "c'e' gia' un server in esecuzione (pid $others): fermalo prima di avviarne un altro" >&2; exit 1
    fi
    if pgrep -f "acquireVphi.py" >/dev/null; then
        echo "acquireVphi.py e' in esecuzione: usa gia' l'oscilloscopio, non avvio il server" >&2; exit 1
    fi
    [[ -x "$PYTHON" ]] || { echo "python non trovato: $PYTHON (imposta PYTHON=...)" >&2; exit 1; }
}

do_stop() {
    local pid
    if ! pid="$(running_pid)"; then
        local others; others="$(other_instances)"
        if [[ -n "$others" ]]; then
            echo "nessun server avviato con '$0 start'; altri server attivi: pid $others (fermali con kill <pid>)"
        else
            echo "server non attivo"
        fi
        return 0
    fi
    echo "fermo il server (pid $pid)…"
    kill -TERM "$pid"
    for _ in $(seq 1 30); do
        kill -0 "$pid" 2>/dev/null || { rm -f "$PIDFILE"; echo "fermato"; return 0; }
        sleep 0.5
    done
    echo "il server non si e' fermato in 15 s (acquisizione lunga in corso?): riprova o kill -9 $pid" >&2
    return 1
}

do_start() {
    check_free
    mkdir -p "$DATA"
    cd "$DIR"
    echo "=== $(date -Iseconds) avvio: $PYTHON webui/server.py $*" >> "$LOGFILE"
    nohup "$PYTHON" -W ignore webui/server.py "$@" >> "$LOGFILE" 2>&1 &
    local pid=$!
    echo "$pid" > "$PIDFILE"
    # attende che la porta sia in ascolto (connessione a scope ed elettronica: qualche secondo)
    for _ in $(seq 1 40); do
        if ! kill -0 "$pid" 2>/dev/null; then
            rm -f "$PIDFILE"
            echo "il server si e' chiuso subito; ultime righe di $LOGFILE:" >&2
            tail -n 20 "$LOGFILE" >&2; exit 1
        fi
        if port_busy; then
            echo "server attivo (pid $pid): http://localhost:$PORT   log: $LOGFILE"
            echo "da un altro computer: ssh -L $PORT:localhost:$PORT $(whoami)@$(hostname -s)"
            return 0
        fi
        sleep 0.5
    done
    echo "server avviato (pid $pid) ma la porta $PORT non risponde ancora: guarda $LOGFILE" >&2
}

case "$cmd" in
    fg)
        check_free
        cd "$DIR"
        echo "http://localhost:$PORT  (Ctrl+C per fermare)"
        exec "$PYTHON" -W ignore webui/server.py "$@"
        ;;
    start) do_start "$@" ;;
    stop) do_stop ;;
    restart) do_stop && do_start "$@" ;;
    status)
        if pid="$(running_pid)"; then echo "server attivo (pid $pid), avviato con '$0 start'"
        elif [[ -n "$(other_instances)" ]]; then echo "server attivo, avviato in altro modo (pid $(other_instances | tr '\n' ' '))"
        else echo "server non attivo"; fi
        if port_busy; then echo "porta $PORT in ascolto: http://localhost:$PORT"; else echo "porta $PORT libera"; fi
        ;;
    log) tail -n 50 -f "$LOGFILE" ;;
esac
