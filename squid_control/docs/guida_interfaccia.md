# Guida all'interfaccia SQUID WP e alla calibrazione del punto di lavoro

Per chi usa l'elettronica Magnicon XXF-1 (3 canali, SQUID a due stadi) e l'oscilloscopio TBS2104B
del laboratorio. L'interfaccia sostituisce SQUIDViewer per regolare il punto di lavoro (WP),
misurare la curva V–Φ e il rumore.

Dettagli tecnici e stato del lavoro: `README.md` e `docs/HANDOFF_2026-11-27.md`.

## 1. Collegamenti

| Strumento | Ingresso | Note |
|---|---|---|
| Uscite SQUID 1, 2, 3 | oscilloscopio CH1, CH2, CH3 | ingresso 1 MΩ, sonda impostata a 1X |
| Monitor del generatore (MON/BRC) | CH4 | uscita unica, comune ai tre canali |
| Elettronica | USB (`/dev/magnicon`) | |
| Oscilloscopio | rete, 100.100.100.3 | |

## 2. Avvio

Dalla cartella `~/BAWSHA_development/squid_control`:

```bash
./webui.sh start     # avvia il server in background
./webui.sh status    # e' attivo?
./webui.sh stop      # lo ferma (rimette l'oscilloscopio in acquisizione continua)
```

Poi si apre http://localhost:8765. Il server accetta solo connessioni locali. Da un altro
computer si apre un tunnel:

```bash
ssh -L 8765:localhost:8765 bausciadaq@bauscia-work-01
```

Si può usare anche il port forwarding di VS Code.

Seriale e oscilloscopio possono essere usati da **un solo programma alla volta**. Prima di
lanciare `scripts/acquireVphi.py` o SQUIDViewer va fermato il server (`./webui.sh stop`).
`webui.sh` rifiuta di partire se trova un altro server o `acquireVphi.py` attivi.

## 3. Chi polarizza cosa (SQUID a due stadi)

| Parametro | Agisce su | Effetto pratico |
|---|---|---|
| **I** (sorgente ausiliaria) | sensore (1° stadio) | bias del sensore; con I a zero la modulazione sparisce |
| **Phib** (Bias) | sensore | flusso del sensore (bobina di feedback, la stessa del FLL); asse X della V–Φ |
| **Ib** (Bias) | array (2° stadio) | bias dell'array; sposta l'uscita (~75 mV/µA) con pendenza quasi costante |
| **Vb** (Bias) | preamplificatore | riferimento; sposta poco l'uscita (~0,75 mV/µV) e, cambiato di molto, peggiora la pendenza |
| **PhiX** (sorgente ausiliaria) | (array) | **non agisce** su questo sistema: va lasciato con "PhiX disconnect" attivo |

La tabella dei ruoli della guida sul wiki attribuisce Ib e Vb al sensore e I all'array: non è
corretta (manuale XXF-1 p. 24–35 e prove del 27/11/2026).

## 4. La pagina

### Intestazione

| Controllo | Funzione |
|---|---|
| scope / elettronica | stato delle connessioni (verde = connesso). Se l'USB si stacca: "riconnetti elettronica" |
| ▶ run / ■ stop | avvia o ferma l'acquisizione. Con stop l'oscilloscopio torna in acquisizione continua e si può usare dal pannello frontale |
| senza tee (÷2) | tutte le tensioni sono quelle sulla linea verso la RFSoC (carico 50 Ω). Il ÷2 è automatico e accanto se ne vede lo stato: in V-Φ è sempre acceso (a ~100 Hz la RFSoC non carica la linea e l'oscilloscopio legge la tensione a vuoto, il doppio); nel rumore è spento con il tee (ai MHz il tee legge già la linea) e acceso senza. Spunta la casella solo se l'oscilloscopio è da solo sull'uscita SQUID |
| medie | media hardware dell'oscilloscopio (serve il monitor acceso: trigger su CH4) |
| vista | tempo oppure XY (uscita in funzione del flusso) |
| CH4 sovrapposto | rampa del generatore tratteggiata sui grafici nel tempo |
| retta WP, fit ± | in XY: retta di pendenza VΦ al WP e semiampiezza della finestra del fit (default ±0,035 Φ0) |
| rumore, finestre, µΦ0/√Hz | modo rumore (§6) |
| file, nota, salva | salva l'ultimo record con stato dell'elettronica e analisi V–Φ in `data/<file>.h5` |
| scritture: OFF / ARMATE | finché è OFF nessun comando modifica l'elettronica. Ogni scrittura viene riletta e registrata in `data/actions.log` |

### Grafici CH1–CH4

- **Vista tempo:** tracce dell'oscilloscopio. Sopra ogni grafico ci sono media, σ, picco-picco e
  passo del convertitore; "CLIP" indica che il segnale esce dalla scala.
- **Vista XY:** sul canale con il monitor acceso la curva è disegnata in funzione di Φ − Φ(WP),
  in Φ0:
  - il fronte di salita della rampa è a colori;
  - i punti del fit sono in magenta;
  - la retta rossa ha la pendenza VΦ al WP.
- **Riquadro della vista XY:**
  - VΦ(WP) ± errore, in tensione di linea (50 Ω);
  - V(WP);
  - pendenza massima |dV/dΦ| e sua distanza dal WP;
  - periodo Φ0 in µA di Phib.
- **Punto di lavoro (WP):** il centro della rampa, cioè il valore in continua di Phib, dove lo
  SQUID sta a generatore spento.
- **Zoom (solo visualizzazione):**
  - trascina per zoomare su un riquadro (una banda sottile agisce su un solo asse);
  - Shift+trascina per spostare;
  - Ctrl+rotella per zoomare attorno al cursore;
  - doppio click o ⌂ per tornare alla vista intera.
- **PNG e CSV:** salvano il grafico e i dati, con lo stato dell'elettronica nell'intestazione.

### Pannelli PSD CH1–CH3

Mostrano lo spettro di rumore in modo rumore (§6). Nell'intestazione:
- i livelli medi in 10–100 kHz e in 1–10 MHz;
- il VΦ usato per la conversione in flusso, con la sua origine;
- il numero di record e di finestre;
- "parziale", con il tempo stimato, finché non si raggiunge il numero di finestre richiesto.

Il CSV contiene sempre sia S_V (V²/Hz di linea) sia √S_Φ (µΦ0/√Hz).

### Schede SQUID 1–3

- **In alto:** lo stato letto dall'elettronica ogni 2 s, cioè bias, sorgenti, modo, Mode palette,
  generatore, ADC (temperatura, V−Vb, uscita) e VΦ dell'ultimo fit.
- **Sotto:** i controlli, attivi solo con le scritture armate. Si scrive il valore e si preme
  "imposta":
  - **Bias e modo:** Ib, Vb, Phib, AMP/FLL;
  - **Sorgenti ausiliarie:** PhiX, I con il suo range, interruttori "I a zero", "PhiX a zero",
    "PhiX disconnect";
  - **Mode palette:** Rf e RfX @ Amp/FLL, Ext. Flux, guadagno e banda dell'amplificatore, GBP,
    Input termination, segni. Si modificano più voci e poi si preme "applica modifiche";
  - **Generatore 1:** sorgente (Phib o Ib), forma d'onda, ampiezza picco-picco in µA,
    divisore (0 = ~22 Hz), "G1 on", "monitor". Il monitor è uno solo: accenderlo su un
    canale lo spegne sugli altri e mette il trigger su CH4.

### Oscilloscopio e Log

- **Oscilloscopio:** V/div, offset, posizione e sonda per canale; base dei tempi, record,
  trigger; "autoscala CH1-4".
- **Log:** messaggi ed errori. Il campo comandi invia comandi grezzi all'elettronica (`z8` legge
  il dump). Serve solo per diagnosi.

## 5. Calibrazione del punto di lavoro

Si fa un canale alla volta, in modo AMP, guardando la curva V–Φ complessiva (sensore + array)
con il generatore su Phib. Obiettivo: la pendenza VΦ al WP più alta possibile **senza
aumentare il rumore in flusso** (§6), con V(WP) ≈ 0. V(WP) ≈ 0 serve perché il FLL aggancia
dove l'uscita vale zero.

### Preparazione

1. Controlla nella scheda del canale:
   - modo AMP;
   - Input termination @ Amp attivo;
   - Amp bandw. 20 MHz;
   - "PhiX disconnect" attivo;
   - "I a zero" e gli altri "a zero" spenti.
2. Arma le scritture.
3. Generatore 1 del canale:
   - sorgente Phib, forma triangle;
   - ampiezza 120–150 µA pp, cioè circa 3 Φ0 (un Φ0 ≈ 44–45 µA di Phib);
   - divisore 0 (~22 Hz);
   - "configura", poi "G1 on" + "monitor" e "applica".
4. Vista XY. Nel riquadro compaiono VΦ, V(WP), pendenza massima e periodo. Se compare
   "monitor acceso su più canali" o "serve il generatore 1…", correggi il generatore.

### Regolazione

1. **I (sensore).** Varia I a passi di 2–3 µA e guarda la pendenza massima e il picco-picco.
   Ci si ferma dove la pendenza è massima, ma va poi verificato il rumore. Il 27/11 su ch2 e ch3
   abbassare I ha aumentato la pendenza, ma il rumore in flusso è risultato circa 4 volte
   quello di ch1: il confronto con i valori precedenti è ancora da fare.
2. **Ib (array).** La pendenza ha un plateau largo in Ib (alcuni µA). Dentro il plateau, usa Ib
   per portare la parte più ripida della curva vicino a V = 0.
3. **Phib.** Nel riquadro, "max |dV/dΦ| a +x Φ0 dal WP" dice dove sta il punto più ripido.
   Per portarlo al WP aumenta Phib di x × periodo. Esempio: +0,08 Φ0 con periodo 45 µA vuol
   dire Phib + 3,6 µA. Ripeti finché |x| < 0,01 Φ0.
4. **Vb.** Corregge il residuo di V(WP), fino a |V(WP)| < 5 mV. Più
   Vb abbassa l'uscita. Evita variazioni grandi: per spostamenti grossi usa Ib.
5. **Verifica.** VΦ al WP (riquadro, retta rossa) vicino alla pendenza massima e V(WP) ≈ 0.

Valori raggiunti il 27/11/2026 (VΦ di linea, carico 50 Ω):

| | I [µA] | Ib [µA] | Phib [µA] | Vb [µV] | VΦ [V/Φ0] |
|---|---|---|---|---|---|
| ch1 | 40,86 | 9,55 | 0,79 | 105,07 | 1,4 |
| ch2 | 13,50 | 8,30 | −2,31 | 135,8 | 1,3 |
| ch3 | 17,49 | 11,30 | −45,26 | 163,62 | 1,2 |

### Con gli script (stessa procedura, automatica)

Il server deve essere attivo, con il generatore 1 su Phib e il monitor sul canale. Gli script
armano da soli le scritture e alla fine rimettono tutto com'era, tranne `wp.py` e
`restore_state.py --apply`, che lasciano i valori nuovi.

```bash
python tools/wp/scan.py 2 I 10:30:2.5             # un parametro alla volta, poi ripristino
python tools/wp/grid.py 2 12,13.5,15 6.5,7,7.5,8  # griglia I x Ib della pendenza massima
python tools/wp/wp.py 2 13.5 8.3                  # imposta I, Ib e rifinisce Phib e Vb
python tools/wp/save_state.py                     # salva configurazione e VPhi in data/
python tools/wp/restore_state.py data/squid_state_....json --ch 2 --apply   # torna a uno stato salvato
```

`restore_state.py` senza `--apply` mostra solo le differenze. Si usa `python` dell'ambiente
`bawenv` (`/home/installs/bawenv/bin/python`).

### Alla fine

- Salva lo stato con `tools/wp/save_state.py`. Il file serve anche alla pagina per convertire
  la PSD in flusso.
- In SQUIDViewer i setup vanno salvati con il generatore spento.
- Prima di misurare con `acquireVphi.py`: ferma il server.

## 6. Misura del rumore

1. **Spegni il generatore 1 sul canale da misurare.** Meglio su tutti i canali. Il pannello
   segnala "generatore acceso".
2. Imposta "finestre" (es. 20) e premi "rumore". L'oscilloscopio passa a 200 000 punti a
   125 MS/s con CH1–3 in AC; la scala si regola da sola. Premendo di nuovo "rumore" tornano le
   impostazioni V–Φ.
3. Ogni record dura 1,6 ms e ne contiene 2 finestre. Il trasferimento richiede circa 7 s,
   quindi con 20 finestre lo spettro completo arriva in circa 70 s.
4. Lo spettro copre 1 kHz – 50 MHz:
   - sotto 200 kHz, finestre da 1,05 ms (risoluzione 954 Hz);
   - sopra 200 kHz, finestre da 33 µs (risoluzione 30,5 kHz), che danno una curva molto meno
     rumorosa.

   Sopra 20 MHz conta la banda dell'amplificatore (20 MHz).
5. **µΦ0/√Hz** divide per il VΦ dell'ultimo fit V–Φ del canale. Se il WP è cambiato dopo il fit,
   il pannello lo segnala: rifai il fit (generatore su Phib e monitor sul canale, qualche
   secondo in vista XY) e poi rimisura il rumore.
6. Se cambi un parametro del canale, la media riparte da zero.

Riferimento del 27/11/2026: rumore bianco 1–10 MHz di 0,45 µΦ0/√Hz su ch1 e circa 1,7 su ch2
e ch3. C'è una riga a 49,45 MHz, presente nel segnale.

## 7. Problemi frequenti

| Sintomo | Cosa fare |
|---|---|
| "scope: NON connesso" | Il server riprova ogni 5 s. Se l'oscilloscopio non risponde nemmeno al pannello, riavviarlo. Gli errori sono in `data/scope.log` |
| "elettronica: NON connessa" o errori di I/O | "riconnetti elettronica" (succede se l'USB si stacca e torna come altro `ttyUSB`) |
| "trigger forzato: media non sincronizzata" | Con le medie serve il monitor acceso su un canale (trigger su CH4) |
| CLIP | Il segnale esce dalla scala: aumenta V/div o usa "autoscala" |
| VΦ: "meno di un periodo…", "monitor piatto" | Aumenta l'ampiezza del generatore (≥ 2 Φ0) o controlla che il monitor sia acceso sul canale giusto |
| Le scritture non hanno effetto | Le scritture devono essere ARMATE. Ogni scrittura è nel log, con l'esito della verifica |
