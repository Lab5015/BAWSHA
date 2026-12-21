# monitoring_gui – monitor BAW via web

Versione web del monitor dei cristalli BAW (oggi GUI Tk nel repo `sloppate`, `gui/`). I calcoli
sono nella libreria BAWSHA `src/analysis`. Qui c'è la parte lato server:

| Modulo | Cosa fa |
|---|---|
| `bawmon/settings.py` | percorsi: file `.gw`, cache, tabelle del run (modificabili con variabili d'ambiente) |
| `bawmon/cache.py` | cache unica dei risultati per (file chiuso, tono) |
| `bawmon/daemon.py` | demone che riempie la cache ogni 15 minuti |
| `bawmon/period.py` | distribuzioni ed eventi del filtro ottimo su un intervallo qualsiasi |
| `bawmon/squidcal.py` | V_Φ degli SQUID e conversione in flusso |
| `cache_daemon.sh` | avvio, arresto e stato del demone |

Il server web non c'è ancora: verrà costruito su questi moduli una scheda alla volta.

## Cache unica

C'è **una sola cache per tutti**, in `~/.cache/baw_monitor` dell'utente che fa girare il demone
(si cambia con `BAW_CACHE_DIR`). I file `.gw` sono gli stessi per tutti (NAS), quindi ogni
risultato si calcola una volta sola, da chi ne ha bisogno per primo (il demone o il server), e
poi si riusa. Occupa circa 140 MB al giorno; i giorni più vecchi di 30 giorni si cancellano da
soli. È l'unica cancellazione automatica e tocca solo le cartelle `<ddmmyy>_gw` della cache. Il
codice rifiuta una cartella di cache che stia dentro la cartella dei dati.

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
cd ~/BAWSHA_squid/monitoring_gui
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

## Tabelle del run

Il filtro ottimo usa la tabella dei modi (`BAW_MODE_TABLE`); il riassunto dei fit usa la
calibrazione degli SQUID (`BAW_SQUID_TABLE`). Sono dati, non codice: stanno nella cartella del run,
`~/data/runs/Run12/monitoring/` (vedi il README lì), e il monitor le legge soltanto.

## Test

```bash
cd ~/BAWSHA_squid/monitoring_gui
PYTHONPATH=../src:. /home/installs/bawenv/bin/python tests/test_cache.py
```
