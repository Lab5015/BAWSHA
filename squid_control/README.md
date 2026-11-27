# squid_control – elettronica SQUID Magnicon XXF-1 e oscilloscopio TBS2104B

Controllo da script dell'elettronica SQUID Magnicon XXF-1 (3 canali, SQUID a due stadi), senza
SQUIDViewer, e lettura delle uscite con l'oscilloscopio Tektronix TBS2104B. Comprende
un'interfaccia web per la regolazione del punto di lavoro (curva V–Φ).

Il protocollo seriale dell'elettronica non è documentato da Magnicon: è stato ricostruito dal
traffico USB di SQUIDViewer (`docs/protocollo_magnicon_xxf1.md`). Le scale fisiche sono
ricavate da pochi punti, quindi approssimate.

## Collegamenti

| Strumento | Collegamento | Note |
|---|---|---|
| Elettronica XXF-1 | USB, FTDI `0403:c7a1`, porta `/dev/magnicon` | regola udev in `setup/` |
| TBS2104B | LAN, `TCPIP::100.100.100.3::4000::SOCKET` | ingresso 1 MΩ, sonde impostate a 1X |
| CH1, CH2, CH3 | uscite SQUID 1, 2, 3 | |
| CH4 | monitor del generatore (MON/BRC), comune ai 3 canali | 1 Vpp fisso, indipendente dall'ampiezza impostata |

## Struttura

| Percorso | Contenuto |
|---|---|
| `squidctl/xxf1.py` | driver seriale: frame e checksum, dump `z8` decodificato, ADC, setter con verifica sul dump |
| `squidctl/scope.py` | TBS2104B a 4 canali, sequenza singola, trasferimento binario, media hardware |
| `webui/server.py` | server web (tornado) che legge i due strumenti e inoltra i comandi |
| `webui/static/index.html` | pagina web: grafici tempo e XY, controlli per canale, impostazioni dell'oscilloscopio |
| `tests/test_xxf1_offline.py` | test del protocollo sulle catture (senza hardware) |
| `tests/check_xxf1_readonly.py` | primo contatto con l'elettronica, solo letture |
| `setup/` | regola udev e script di installazione (sudo, una volta per macchina) |
| `docs/` | `HANDOFF.md` (lavoro di ricostruzione su Windows) e riferimento del protocollo |
| `captures/` | trascrizioni delle catture USB e setup `.stp` di esempio, usati dai test |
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

- Un solo programma alla volta deve usare la porta seriale e il socket dell'oscilloscopio:
  con il server attivo non lanciare `scripts/acquireVphi.py`.
- Le scritture verso l'elettronica sono bloccate finché non si arma l'interfaccia
  ("scritture: OFF" → "ARMATE"). Ogni scrittura viene riletta dal dump `z8` e registrata
  in `data/actions.log`.
- Non sono mai stati scritti: Io, heater, Source Mode. Il driver non li espone.
- Interruttori "I on", "PhiX on", "PhiX disconnect": codifica presa dalle catture, ma non
  ancora provata da script.
- Il bit 19 del registro `a` vale 1 quando PhiX è **scollegato** (verificato sulle catture;
  il protocollo ricostruito ipotizzava il contrario).
- Monitor del generatore: l'uscita è unica. L'interfaccia lo tiene acceso su un solo canale
  alla volta e mette il trigger su CH4, 0 V, fronte di salita.
- Medie: media hardware del TBS. Serve un trigger stabile; ogni acquisizione mediata richiede
  ~0,25 s (16 medie ≈ 4 s per frame). Se il trigger manca il server lo forza e la pagina
  segnala "media non sincronizzata".
- Durante l'acquisizione il TBS è in sequenza singola e riporta il trigger in NORMAL; torna AUTO
  alla chiusura del server o con stop.
- "÷2 (50 Ω)": divisione per 2 di `acquireVphi.py`, spenta di default. A 1 MΩ l'oscilloscopio
  misura la tensione a vuoto dell'uscita; il ÷2 vale solo per riferire la misura a un carico di
  50 Ω, e solo se l'uscita ha 50 Ω in serie (non ancora misurato).
- Dati a 2 byte: il TBS dichiara `BYT_Or MSB` ma invia prima il byte meno significativo
  (verificato).
