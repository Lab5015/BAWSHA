# monitoring_gui – monitor BAW via web

Versione web del monitor dei cristalli BAW (oggi GUI Tk nel repo `sloppate`, `gui/`). I calcoli
sono nella libreria BAWSHA `src/analysis`. Come si usa la pagina: [GUIDA.md](GUIDA.md).
Qui c'è la parte lato server:

| Modulo | Cosa fa |
|---|---|
| `bawmon/settings.py` | percorsi: file `.gw`, cache, tabelle del run (modificabili con variabili d'ambiente) |
| `bawmon/cache.py` | cache unica dei risultati per (file chiuso, tono) |
| `bawmon/daemon.py` | demone che riempie la cache ogni 15 minuti |
| `bawmon/period.py` | distribuzioni ed eventi del filtro ottimo su un intervallo qualsiasi |
| `bawmon/squidcal.py` | V_Φ degli SQUID e conversione in flusso |
| `cache_daemon.sh` | avvio, arresto e stato del demone |
| `bawmon/cryo.py`, `bawmon/proteox_grafana.py` | temperature del criostato da Grafana (sola lettura), in cache per giorno |
| `bawmon/event.py` | tutti i toni attorno a un istante (Event inspector) |
| `webapp/server.py` | server web (tornado) e API |
| `webapp/overview.py` | scheda Overview: un PNG per tono dalla cache |
| `webapp/dq.py` | schede PSD, Fit results, Coverage & timing, RMS, Spectrogram |
| `webapp/summary.py` | scheda Summary table: code e eventi OF di ogni tono su un periodo |
| `webapp/an_tabs.py` | schede Rayleigh (con i campioni grezzi più forti) e Filtered (OF) |
| `webapp/event_tab.py` | scheda Event inspector: figura interattiva, export |
| `webapp/webagg.py` | figure matplotlib interattive nella pagina (WebAgg: toolbar, zoom, clic) |
| `webapp/banner.py` | temperature del criostato nel banner |
| `webapp/ofconfig.py` | file di configurazione del filtro ottimo caricati dalla pagina |
| `webapp/jobs.py` | memoria LRU e calcoli in background condivisi fra tutte le pagine aperte |
| `webapp/common.py`, `webapp/timeaxis.py` | colori, gruppi, PNG; asse dei tempi con i salti fra giorni compressi (dalla GUI) |
| `webapp/static/` | la pagina: `index.html`, `app.js`, `dq.js`, `an.js`, `style.css`; `mpl.js` viene da matplotlib |
| `web_server.sh` | avvio, arresto e stato del server web |

Ci sono tutte le schede della GUI Tk: Data quality (Overview, PSD, Fit results, Coverage & timing,
RMS, Spectrogram) e Analysis (Summary table, Rayleigh, Filtered (OF), Event inspector), più il file
di configurazione del filtro ottimo e le temperature del criostato nel banner.

## Cache unica

C'è **una sola cache per tutti**, in `~/.cache/baw_monitor` dell'utente che fa girare il demone
(si cambia con `BAW_CACHE_DIR`). I file `.gw` sono gli stessi per tutti (NAS), quindi ogni
risultato si calcola una volta sola, da chi ne ha bisogno per primo (il demone o il server), e
poi si riusa. Occupa circa 140 MB al giorno (circa 4 minuti di calcolo per giorno).

Il demone tiene in cache gli ultimi 2 giorni chiusi. Gli altri giorni si aggiungono dalla pagina:
si spuntano nella lista dei giorni e si preme **Add selected to cache**. Il server calcola tutto quello
che calcola il demone (Data quality e Analysis), a priorità minima e su una coda a parte, quindi le altre
schede restano usabili. Ripremere il tasto ricontrolla i giorni: quelli già completi si chiudono in pochi
secondi.

La cache ha un limite di dimensione (`BAW_CACHE_MAX_GB`, oppure `--max-gb` del demone; default 20 GB).
Sopra il limite il demone cancella cartelle di giorni intere, cominciando da quelle scritte meno di
recente, e mai quelle dei giorni che tiene lui. È l'unica cancellazione automatica e tocca solo le
cartelle `<ddmmyy>_gw` della cache. Il codice rifiuta una cartella di cache che stia dentro la cartella
dei dati.

Più processi possono scrivere nella cache insieme senza danni:
- ogni file si scrive con un nome temporaneo univoco nella stessa cartella e poi si rinomina
  sul nome finale, in modo atomico. Chi legge vede il file vecchio o quello nuovo, mai un file
  scritto a metà. Nella GUI il nome temporaneo era fisso (`.<tono>.tmp.npz`). Con la scrittura
  della GUI, il test `test_concurrent_writers` (6 processi sulla stessa voce) dà circa 3 scritture
  fallite su 4 e 194 letture di file rotti su 9600; con quella nuova nessuna;
- ogni voce si calcola sotto un lock (`fcntl.flock`): se il server chiede una voce che il demone
  sta calcolando, aspetta e poi la legge, senza ricalcolarla.

Una voce è scaduta se cambiano la dimensione o la data di modifica del file `.gw`, o la versione
del prodotto. I file `.gw` si aprono solo se chiusi (`rw.gw_handler.open_closed`): mai quello di
oggi, né uno modificato negli ultimi 5 minuti, e sempre in sola lettura.

## Demone

```bash
cd ~/BAWSHA_development/monitoring_gui
./cache_daemon.sh start      # in background, sopravvive alla chiusura del terminale
./cache_daemon.sh status
./cache_daemon.sh log
./cache_daemon.sh stop
./cache_daemon.sh once --files 191226.gw 201226.gw    # questi giorni, una volta, in primo piano
```

Ne gira uno solo: un secondo esce subito (lock su `daemon.lock` nella cache). Gira con priorità
minima (nice 19), un tono alla volta. Se cambia il codice (`bawmon` o la libreria BAWSHA) si
riavvia da solo, così non scrive voci calcolate con codice vecchio. Lo script usa `src/` del clone
prima della copia di BAWSHA installata in `bawenv`, che non si può aggiornare.

## Server web

```bash
cd ~/BAWSHA_development/monitoring_gui
./web_server.sh start        # porta 8050; in background, sopravvive alla chiusura del terminale
./web_server.sh status
./web_server.sh restart      # dopo una modifica del codice Python (i file in static/ arrivano subito)
./web_server.sh stop
```

Ascolta solo su localhost. Per aprirlo: in VS Code collegato a questa macchina, scheda *Ports* →
*Forward a Port* → 8050, poi <http://localhost:8050>; da fuori, `ssh -L 8050:localhost:8050
<utente>@<questa macchina>`. Il collegamento funziona per ogni utente della macchina, ma non c'è
autenticazione: per questo il server non ascolta sulla rete. Ne gira uno solo, per tutti: i
risultati e i calcoli in corso sono condivisi fra le pagine aperte. Il link nella barra
dell'indirizzo riporta scheda, cristallo, giorni, periodo, config e istante dell'evento e si
può passare a un collega.

Banner: i giorni mostrati (o il periodo di Analysis) e le temperature del criostato (MC e cold
plate, medie di 1 minuto) lette da Grafana con le credenziali in `~/.config/bawsha/grafana.json`
(`BAW_GRAFANA`), solo `SELECT`. Le serie dei giorni passati restano in cache (`cryo.csv`).

**Data quality**, sui giorni scelti a sinistra. Con i giorni in cache una scheda calcola da sola
quando la si apre (frazioni di secondo); altrimenti aspetta il suo tasto, perché legge i file grezzi.

- **Overview**: un riquadro per tono del cristallo scelto: PSD (o ASD in flusso, con il V_Φ della
  tabella o quello scritto a sinistra) con il fit di Lorentz, RMS a blocchi e spettrogramma con il
  centro di Lorentz. Legge solo la cache; un tono non ancora in cache è segnato come tale. Ogni 5
  minuti la pagina passa ai giorni nuovi e ricarica le voci mancanti.
- **PSD**: tutta la selezione o a pezzi di N ore (uno, o tutti sovrapposti), segmento di Welch,
  fit di Lorentz ± N Hz; zoom, scala log e unità si cambiano senza ricalcolare.
- **Fit results**: tabella e grafici dei parametri dei fit dell'ultima PSD.
- **Coverage & timing**: controlli dei tempi per file (blocchi mancanti, duplicati, salti indietro,
  buchi fra file) e blocchi presenti per tono; in cache per file.
- **RMS**: RMS a blocchi / mediana, gradini e spike; soglia e finestra senza ricalcolare.
- **Spectrogram**: fette di N blocchi, banda a scelta, centro di Lorentz.

**Analysis**, su un periodo qualsiasi (al massimo 31 giorni), con i parametri del filtro ottimo di
default o da un file di configurazione (CSV come `data/mode_table_run12.csv`; il file caricato
resta sul server per tutti, il filtro si rifà sui dati grezzi per i suoi toni ed è in cache).

- **Summary table**: le code (3σ, 5σ) grezze e filtrate e gli eventi del filtro ottimo di ogni
  tono. Le soglie dei flag si cambiano senza ricalcolare. Le voci che mancano dalla cache si
  calcolano dai file grezzi (circa 4 s per tono e giorno), con barra di avanzamento e tasto Stop.
  Un clic sulla colonna OF apre l'evento nell'Event inspector.
- **Rayleigh**: sopravvivenza di |z| grezzo e |y| filtrato in unità di σ, con il dettaglio della
  coda; doppio clic su un riquadro (o il tasto del tono) mostra i campioni grezzi più forti.
- **Filtered (OF)**: gli eventi sopra soglia (la soglia sale per mostrarne al massimo N),
  ordinabili; un clic apre l'evento nell'Event inspector.
- **Event inspector**: tutti i toni attorno a un istante (di default l'evento OF più forte del
  periodo). In cima la mappa delle coincidenze, sotto i toni di un cristallo (I, Q, |z|, |y|).
  La figura è interattiva (matplotlib WebAgg): toolbar con zoom e pan sull'asse comune, clic per
  scegliere un pannello, doppio clic su una riga della mappa per passare al suo cristallo. Export
  del pannello scelto (PNG, txt) o di tutto (zip).

**Controlli fatti** (19-21/12): i fit dell'Overview (centro, Γ, fondo) e i centri delle fette
sono identici a quelli della GUI su 70 coppie giorno/tono; la Summary del periodo
19/12 23:47 → 20/12 23:47 ha gli stessi 55 eventi OF della GUI e code uguali entro 2·10⁻⁵
(differenza già nota del filtro ottimo in `process.filters`); con un file di configurazione
(tb_3C, 20/12 01-02) code ed evento uguali alla GUI entro 2·10⁻⁷; i dati dell'Event inspector
all'evento più forte (tb_3C, SNR 5.9) sono quelli della GUI (t, z, I, Q identici, |y| entro 5·10⁻⁶).

## Tabelle del run

Il filtro ottimo usa la tabella dei modi (`BAW_MODE_TABLE`); il riassunto dei fit usa la
calibrazione degli SQUID (`BAW_SQUID_TABLE`). Sono dati, non codice: stanno nella cartella del run,
`~/data/runs/Run12/monitoring/` (vedi il README lì), e il monitor le legge soltanto.

## Test

```bash
cd ~/BAWSHA_development/monitoring_gui
PYTHONPATH=../src:. /home/installs/bawenv/bin/python tests/test_cache.py
PYTHONPATH=../src:. /home/installs/bawenv/bin/python tests/test_webapp.py
```
