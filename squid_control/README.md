# squid_control – elettronica SQUID Magnicon XXF-1 e oscilloscopio TBS2104B

Controllo da script dell'elettronica SQUID Magnicon XXF-1 (3 canali, SQUID a due stadi), senza
SQUIDViewer, e lettura delle uscite con l'oscilloscopio Tektronix TBS2104B. Comprende
un'interfaccia web per la regolazione del punto di lavoro (curva V–Φ).

Il protocollo seriale dell'elettronica non è documentato da Magnicon: è stato ricostruito dal
traffico USB di SQUIDViewer (`docs/protocollo_magnicon_xxf1.md`). Le scale fisiche sono
ricavate da pochi punti, quindi approssimate.

Per usare l'interfaccia e calibrare il punto di lavoro: [docs/guida_interfaccia.md](docs/guida_interfaccia.md).
Stato del lavoro e prossimi passi: [docs/HANDOFF_2026-11-27.md](docs/HANDOFF_2026-11-27.md).

## Collegamenti

| Strumento | Collegamento | Note |
|---|---|---|
| Elettronica XXF-1 | USB, FTDI `0403:c7a1`, porta `/dev/magnicon` | regola udev in `setup/` |
| TBS2104B | LAN, VXI-11 `TCPIP::100.100.100.3::INSTR` | ingresso 1 MΩ, sonde impostate a 1X |
| CH1, CH2, CH3 | uscite SQUID 1, 2, 3 | |
| CH4 | monitor del generatore (MON/BRC), comune ai 3 canali | 1 Vpp fisso, indipendente dall'ampiezza impostata |

## Struttura

| Percorso | Contenuto |
|---|---|
| `squidctl/xxf1.py` | driver seriale: frame e checksum, dump `z8` decodificato, ADC, setter con verifica sul dump |
| `squidctl/scope.py` | TBS2104B a 4 canali, sequenza singola, trasferimento binario, media hardware |
| `squidctl/vphi.py` | analisi della curva V–Φ (VΦ al punto di lavoro, periodo) |
| `squidctl/noise.py` | PSD di rumore (Welch a due risoluzioni) e buffer dei record su disco |
| `webui/server.py` | server web (tornado) che legge i due strumenti e inoltra i comandi |
| `webui/static/index.html` | pagina web: grafici tempo e XY, controlli per canale, impostazioni dell'oscilloscopio |
| `tests/test_xxf1_offline.py` | test del protocollo sulle catture (senza hardware) |
| `tests/check_xxf1_readonly.py` | primo contatto con l'elettronica, solo letture |
| `setup/` | regola udev e script di installazione (sudo, una volta per macchina) |
| `docs/` | `guida_interfaccia.md` (guida per gli utenti: pagina e calibrazione del WP), `HANDOFF_2026-11-27.md` (stato e prossimi passi), `HANDOFF.md` (ricostruzione su Windows), riferimento del protocollo |
| `captures/` | trascrizioni delle catture USB e setup `.stp` di esempio, usati dai test |
| `tools/wp/` | script di ottimizzazione del punto di lavoro via server: scan, grid, wp, save_state, restore_state, phix_scan |
| `tools/` | script PowerShell usati per pilotare SQUIDViewer durante le catture |
| `data/` | output locale dell'interfaccia (`*.h5`, `actions.log`), escluso da git |

Le catture `.pcap` originali (~15 MB) non sono nel repository. I documenti in `docs/` citano
la cartella `dati/` della sessione Windows, che qui corrisponde a `captures/`.

## Uso

Dalla cartella `squid_control`, con l'ambiente `bawenv`:

```bash
sudo bash setup/install_udev.sh          # una volta per macchina
python tests/test_xxf1_offline.py        # protocollo, senza hardware
python tests/check_xxf1_readonly.py      # letture dall'elettronica
python webui/server.py                   # http://localhost:8765
```

Il server ascolta solo su 127.0.0.1. Da un altro computer:
`ssh -L 8765:localhost:8765 utente@macchina`, oppure il port forwarding di VS Code.

Da Python:

```python
from squidctl.xxf1 import XXF1
from squidctl.scope import Scope

with XXF1() as e:
    print(e.status(1)["params"])      # Ib, Vb, Phib, PhiX, I, modo, generatori...
with Scope() as s:
    r = s.acquire(force_after=1.0)    # r["t"], r["CH1"] ... r["CH4"] in volt
```

## Avvertenze

- Un solo programma alla volta deve usare la porta seriale e l'oscilloscopio:
  con il server attivo non lanciare `scripts/acquireVphi.py`.
- Oscilloscopio via VXI-11, non via socket (porta 4000). Sul socket, se un programma si chiude
  con risposte non lette (interrotto a metà di una query o di un `CURVe?`), il TBS smette di
  rispondere a tutti i comandi e si sblocca solo riavviandolo (riprodotto il 27/11/2026).
  Su VXI-11 un device clear lo ripristina: il server lo fa a ogni connessione e dopo ogni
  errore, poi riapre la connessione se non basta. Provato con 8 `kill -9` del server durante
  l'acquisizione: nessun blocco. Errori e riconnessioni vanno in `data/scope.log`.
  `scripts/acquireVphi.py` usa ancora il socket: non interromperlo durante l'acquisizione.
- Registro Q del canale 2: cifra 1 = 4 (bit non decodificato, probabilmente "Phio to zero",
  voce n/a su questo modello). È nell'immagine dei registri salvata nei `.stp` del canale 2
  almeno dal 09/11/2026 e SQUIDViewer lo riscrive a ogni caricamento del setup. Provato
  il 27/11/2026 in modo AMP (Q=04 → 00 → 04, generatore su Phib): curva V–Φ, periodo e V(WP)
  invariati entro il rumore (V(WP) entro 4 mV, cioè < 0,003 Φ0), nessun altro registro
  cambiato. In FLL (Rf 10 kΩ, loop agganciato: pendenza uscita/rampa −1,185, residui 11 mV)
  livello medio e pendenza invariati: |Δ| < 0,1 mV su 50 Ω, cioè < 0,5 mΦ0, con generatore
  acceso e spento. Nessun effetto osservabile: lasciato a 04 (`data/test_Q2_bit*.h5`).
- Le scritture verso l'elettronica sono bloccate finché non si arma l'interfaccia
  ("scritture: OFF" → "ARMATE"). Ogni scrittura viene riletta dal dump `z8` e registrata
  in `data/actions.log`.
- Non sono mai stati scritti: Io, heater, Source Mode. Il driver non li espone.
- Registro Q, cifra 0: sono i "Set To Zero" di I e PhiX (negli `.stp` compaiono come
  "I on/off" e "PhiX on/off"). Verificato per I il 27/11/2026: bit = 1 azzera I e la
  modulazione V–Φ sparisce. Per PhiX è per analogia, non verificato.
- Il bit 19 del registro `a` vale 1 quando PhiX è **scollegato** (verificato sulle catture;
  il protocollo ricostruito ipotizzava il contrario).
- Mode palette: tutti i controlli (Rf, RfX, Ext. Flux, Input termination, Amp gain e banda,
  GBP, segni dei guadagni) sono nell'interfaccia. Le codifiche riproducono le scritture di
  SQUIDViewer nella cattura 2 (`tests/test_xxf1_offline.py`); prova dal vivo fatta sul GBP.
- Monitor del generatore: l'uscita è unica. L'interfaccia lo tiene acceso su un solo canale
  alla volta e mette il trigger su CH4, 0 V, fronte di salita.
- Medie: media hardware del TBS. Serve un trigger stabile; ogni acquisizione mediata richiede
  ~0,25 s (16 medie ≈ 4 s per frame). Se il trigger manca il server lo forza e la pagina
  segnala "media non sincronizzata".
- Durante l'acquisizione il TBS è in sequenza singola e riporta il trigger in NORMAL; torna AUTO
  alla chiusura del server o con stop.
- Convenzione: tutte le tensioni (tracce, VΦ, rumore, file salvati) sono quelle sulla linea verso
  la RFSoC, cioè sul carico da 50 Ω. VΦ è quindi il trasferimento flusso → tensione che vede la
  RFSoC.
  - L'uscita Magnicon ha 50 Ω in serie: su un carico da 50 Ω la linea ha metà della tensione a
    vuoto che l'oscilloscopio legge a 1 MΩ. Il ÷2 è automatico, il server lo decide dal modo
    (regola del 10/12/2026):
    - **modo V-Φ: ÷2 sempre acceso.** La rampa è a ~100 Hz, dove la RFSoC (accoppiata in AC) non
      carica la linea neanche con il tee: l'oscilloscopio legge la tensione a vuoto, come prima del
      tee;
    - **modo rumore: ÷2 spento con il tee** (dal 4/12/2026): ai MHz la RFSoC è circa un 50 Ω in
      parallelo e il tee legge già la tensione di linea. **Acceso senza tee.**
  - La presenza del tee è l'unica cosa da indicare: casella "senza tee" nella pagina, oppure server
    avviato con `--senza-tee`, se l'oscilloscopio è da solo sull'uscita SQUID. `tools/misura.py`
    la imposta da sé (`--senza-tee`) e controlla il ÷2 prima di ogni misura.
- Dati a 2 byte: il TBS dichiara `BYT_Or MSB` ma invia prima il byte meno significativo
  (verificato).

## Sensore a due stadi: chi polarizza cosa

Dal manuale XXF-1 (v3.3.21, p. 24, 30, 32, 34), cablaggio standard di Fig. 6:

| Parametro | Agisce su | Note |
|---|---|---|
| I (Source) | sensore (1° stadio) | polarizzazione in tensione tramite Rb; verificato: con I a zero la modulazione sparisce |
| Phib (Bias) | sensore | bobina di feedback ±Φ, la stessa del FLL; è l'asse X della V–Φ complessiva |
| Ib (Bias) | array (2° stadio) | passa per ±V; con Ib sotto la critica dell'array l'uscita resta piatta a −G·Vb |
| PhiX (Source) | array | flusso di bias dell'array; scollegato = Φx ≈ 0, caratteristica di Fig. 12a |
| Vb (Bias) | preamplificatore | tensione di riferimento sottratta alla tensione dell'array ("V−Vb") |

Il tutorial del gruppo attribuisce Ib e Vb al sensore e I all'array: il manuale e la prova
su I dicono il contrario.

## Punto di lavoro e VΦ

Con il generatore 1 su Phib (triangolare) e il monitor acceso su un solo canale, il server
analizza ogni record (`squidctl/vphi.py`). In vista XY la pagina mostra la curva in funzione di
Φ − Φ(WP) [Φ0], la retta di pendenza VΦ nel punto di lavoro e i valori principali. I pulsanti
PNG e CSV di ogni grafico salvano immagine e dati. L'analisi viene salvata anche nell'h5
(attributo `vphi`).

- Punto di lavoro: centro della rampa sul fronte di salita, cioè il Phib in continua.
- Flusso dal tempo (fit lineare della rampa), Φ0 dal periodo della curva (autocorrelazione
  non distorta); VΦ da un fit lineare entro ±0,035 Φ0 (regolabile, "fit ±").
- VΦ è riportato in tensione di linea (carico 50 Ω), come le tracce.
- Confronto con `find_vphi` di `scripts/acquireVphi.py` sui file della Run10 da 2000 punti:
  accordo entro ~5% sui punti di lavoro buoni. Su record lunghi (20000 punti) la finestra di
  ±15 punti di `find_vphi` è troppo stretta (sotto il passo dell'ADC); qui la finestra è in Φ0.
- Test con soluzione nota: `python tests/test_vphi.py` (curva sinusoidale sintetica e toy MC).
  L'errore su VΦ viene dal fit e non include l'incertezza su Φ0 e sul WP: è sottostimato di
  circa il 20% (larghezza del pull 1,18 sul toy MC).
- Avvio della pagina direttamente in XY: `http://localhost:8765/?view=xy`.

## Spettro di rumore (PSD)

Il pulsante "rumore" mette l'oscilloscopio in modo rumore. In questo modo il server calcola per
CH1-3 la PSD (`squidctl/noise.py`, `scipy.signal.welch`) e la pagina la mostra in tre pannelli,
in V²/Hz oppure, con il flag "µΦ0/√Hz", come √S_V/|VΦ|. All'uscita dal modo rumore le impostazioni
V-Φ dell'oscilloscopio vengono ripristinate.

- Va spento il generatore del canale da misurare. Il pannello segnala se è acceso.
- Campionamento: record da 200 000 punti a 100 µs/div, cioè 125 MS/s per 1,6 ms, con CH1-3 in AC
  e scala automatica (≥ 1,3 σ/div).
- Il TBS decima senza filtro antialiasing. Confrontata con un'acquisizione a 1 GS/s, la PSD a
  125 MS/s coincide entro il 5 % fra 0,1 e 50 MHz (27/11/2026, ch2). A 12,5 MS/s il rumore
  ripiegato alza la PSD del 10-15 %: per questo non si usano campionamenti lenti per il basso.
- Banda 1 kHz – 50 MHz. Il limite in basso viene dalla durata del record, perché i record non
  sono contigui. Sopra 20 MHz conta la banda dell'amplificatore XXF-1 ("Amp bandw." 20 MHz
  sui tre canali).
- Welch (Hann, sovrapposizione 50 %) con due finestre sugli stessi record:
  - 2^17 punti = 1,05 ms (Δf 954 Hz, 2 per record) sotto 200 kHz;
  - 2^12 punti = 33 µs (Δf 30,5 kHz, 96 per record) sopra.

  Il campo "finestre" fissa il numero di finestre lunghe, quindi servono finestre/2 record.
- Buffer su disco: `data/noise_buffer.npy` contiene i codici a 8 bit (n_record × 3 × 200 000),
  `data/noise_buffer.json` scale e configurazioni. Si media solo sui record con la stessa
  configurazione del canale (punto di lavoro, generatori, scala): se cambia qualcosa, lo spettro
  riparte. Ogni record su 3 canali richiede ~7 s (VXI-11, 1 byte per punto), quindi 20 finestre
  arrivano in ~70 s. Fino ad allora lo spettro è segnato come parziale.
- VΦ per la conversione: l'ultimo fit V-Φ del canale (monitor acceso su quel canale) oppure, all'avvio,
  l'ultimo `data/squid_state_*.json`. Se il punto di lavoro è cambiato dopo il fit, il pannello lo segnala.
- Test con soluzione nota: `python tests/test_noise.py` (rumore bianco 2σ²/fs, potenza di una
  riga sinusoidale, buffer circolare).
- Riga a 49,45 MHz (~2 mV rms di linea su ch2) presente anche a 1 GS/s: è nel segnale, non è un
  artefatto del campionamento.
