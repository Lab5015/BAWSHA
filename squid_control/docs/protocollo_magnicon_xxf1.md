# Protocollo Magnicon XXF-1 – ricostruzione da catture USB

Fonti: `C:\MagniconData\cattura1.pcap` e `cattura2.pcap` (27/11/2026), SQUIDViewer v3.3.22, 3 canali XXF-1 (tipo `3110`, firmware 0.17).
File di appoggio nella cartella `dati/`: le due catture `.pcap`, `cattura1_transcript.txt`, `cattura2_transcript.txt`, `cattura2_eventi.txt` (ogni scrittura con la variazione nel dump), `cattura2_azioni.log`. Vedi anche `HANDOFF.md`.

Legenda: **[V]** verificato sulle catture, **[I]** ipotesi, **[?]** sconosciuto.
Tutte le scale sono ricavate da pochi punti: vanno considerate approssimate finché non si fa una taratura fine.

## 1. Livello fisico

- Bridge FTDI (VID 0403, PID C7A1) usato tramite `ftd2xx.dll` (D2XX). Un solo programma alla volta.
- Seriale **57600 baud, 7 bit dati, parità pari, 1 stop**, senza controllo di flusso. [V]
- SQUIDViewer svuota i buffer RX/TX prima di ogni comando.

## 2. Frame

Tutto ASCII, terminato da `CR` (0x0D), cifre esadecimali maiuscole.

| Direzione | Formato | Esempio |
|---|---|---|
| Comando | `<` `AA` lettera `S` [dati] `CS` CR | `<01c0005B037` |
| Risposta a lettura | `>` dati `CS` CR | `>2A8E9` |
| Conferma di scrittura | `\|0` `CS` CR | `\|0AC` |

- `AA`: indirizzo del canale (`01`, `02`, `03`; `FF` = broadcast). [V]
- `S`: una cifra. Bit 3 = lettura (`8`…`F`), bit 0–2 = sotto-indice del registro (quasi sempre `0`). [V]
- `CS`: somma dei codici ASCII di tutti i caratteri precedenti, modulo 256, due cifre esadecimali. [V su tutti i frame]
- Tutte le 329 scritture della seconda cattura hanno ricevuto `|0AC`; non ho mai visto un codice di errore. [V]

Scrittura: `<AA` lettera sotto-indice valore. Lettura: `<AA` lettera (`8` + sotto-indice), senza dati; la risposta contiene il valore senza sotto-indice. Verificato per `a8`, `q8`, `T8`, `z8`, `w9`, `x8…xF`.

## 3. Comandi senza registro

| Comando | Significato |
|---|---|
| `T8` | Identificazione: `3110` (tipo) `2C7` (case 711) `051D` (scheda 1309) `0017` (firmware 0.17) [V] |
| `z8` | Dump di tutti i registri, 165 cifre (vedi §5) [V] |
| `x8` | Temperatura: T[°C] = (codice − 594) / 2 [V su 3 canali] |
| `x9` | Costante `2A8`/`2A9` su tutti i canali [?] |
| `xA` | V−Vb: [µV] = (codice − 512) × 2 [V] |
| `xB` | OUT: [V] = (codice − 512) × 0,02 [V] |
| `xC` | +V2: [V] ≈ codice × 0,0201 (622 → 12,5 V) [I] |
| `xD` | −V2: [V] ≈ (codice − 900) × 0,02 (272 → −12,6 V) [I] |
| `xE` | +V3: [V] ≈ codice × 0,0201 (298 → 6,0 V) [I] |
| `xF` | −V3: [V] ≈ (codice − 900) × 0,02 (597 → −6,1 V) [I] |
| `w9` | Lettura contatori di overload (24 cifre) [V] |
| `w1` | Azzeramento contatori di overload [V] |
| `<FFX0320` | Broadcast all'avvio a tutti i baud rate, senza risposta; probabilmente imposta il baud [I] |
| `#AAF0550001` | Sonda all'avvio, senza risposta [?] |

## 4. Registri

"Pos." è la posizione (da 0) della prima cifra nel dump `z`.

| Cmd | Pos. | Cifre | Contenuto | Codifica |
|---|---|---|---|---|
| `a0` | 0 | 7 | Interruttori di configurazione | vedi §6 [V] |
| `b0` | 7 | 1 | Modo | `0` AMP, `1` FLL [V] |
| `c0` | 8 | 5 | Ib | cifre centrali = Ib[µA] × 91 (12 bit); prima e ultima cifra `0` [V] |
| – | 13 | 3 | Io [I] | non modificato (avviso di SQUIDViewer); comando probabile `d` |
| `e0` | 16 | 3 | IoTC | 0x800 + 102 × IoTC[nA/°C] [V, 3 punti] |
| `f0` | 19 | 3 | Vb | Vb[µV] × 2,408 [V, 5 punti] |
| `g0` | 22 | 6 | Vo + altro | prime 3 cifre: Vo ≈ 482 + 2,4 × Vo[µV]; ultime 3 (`024`) [?] |
| `h0` | 28 | 3 | VoTC | 0x800 + 2,05 × VoTC[nV/°C] [V, 3 punti] |
| – | 31 | 4 | [?] | `6646` |
| `j0` | 35 | 3 | Phib | 0x800 + 16,4 × Phib[µA] [V] |
| – | 38 | 7 | [?] | `6466646` |
| `m0` | 45 | 2 | Gain Bandwidth Product | indice 0…18 nell'ordine del menu (0,23 … 7,20 GHz) [V] |
| `n0` | 47 | 1 | Rf @ Amp | indice 0…15: OFF, 0.70, 0.75, 0.91, 1.00, 2.14, 2.31, 2.73, 3.00, 7.00, 7.50, 9.10, 10.0, 23.1, 30.0, 100 kΩ [V] |
| `n1` | 48 | 1 | Rf @ FLL | stessa tabella [V] |
| – | 49 | 12 | [?] | `FFFFFFFFFFFF` |
| – | 61 | 3 | [?] | `800` (forse Phio) |
| `q0` | 64 | 5 | I (sorgente ausiliaria) | 1ª cifra `2` [?]; poi 16 bit: range low = I[µA] × 65,4 × 16; range high = I[µA] × 16,4 × 16 + 1 (bit 0 = range) [V] |
| `r0` | 69 | 3 | PhiX | 0x800 + 16,7 × PhiX[µA] [V] |
| – | 72 | 2 | [?] | `60` |
| `t0` | 74 | 1 | Digital Aux | `0` OFF, `1` OVL, `2` Gen. Clock [V] |
| `u0` | 75 | 10 | Heater | cifre 1–3: tempo in ms; 4–5: PWM (0x40 = 25,1 %) [I]; 8: opzioni automatiche (bit 0 Bias OFF, 1 Other Signals OFF, 2 JJ Voltage Limit OFF, 3 Amp Mode); 9: Wait in s [V] |
| `v0` | 85 | 7 | Frequenza base dei generatori | cifre 2–4 divisore, 5–6 prescaler: 22,131 Hz → `0F3`,`03`; 20 Hz → `10D`,`03`; 10 Hz → `167`,`02`; formula [?] |
| `v1` | 92 | 8 | Generatore 1 | cifra 0 sorgente (`0` Ib, `2` Vb, `6` Phib, `4` I, `5` PhiX); cifra 1 forma d'onda (0 triangle, 1 sawtooth+, 2 sawtooth−, 3 square, 4 sine, 5 noise; +8 = offset ½pp); cifre 3–5 ampiezza pp (Phib: 16,4/µA; Ib: 91/µA); cifra 6 fase (0, 90, 180, 270°); cifra 7 divisore (0 = OFF, n = 2^n) [V] |
| `v2` | 100 | 8 | Generatore 2 | come `v1` [V] |
| `v4` | 108 | 1 | Accensione generatori | bit 0 G1, bit 1 G2, bit 2 monitor [V] |
| `w0` | 109 | 10 | Overload | cifra 0 modo (0 OFF, 1 OVL Detect, 2 Auto Res, 3 DFC); poi soglie OVL, AR, DFC (2 cifre ciascuna, 12,4 per V); ultime 3 cifre passo DFC (≈ 65,5 per µA) [V] |
| – | 119 | 24 | [I] contatori di overload | zeri |
| `U0` | 143 | 3 | AC gain | 0x802 + 270 × gain[%] [V, 3 punti] |
| `S0` | 146 | 2 | Amplificatore | cifra 0: guadagno (0…3 = 1100, 1400, 1700, 2000); cifra 1: banda (0…4 = 0.2, 0.7, 1.5, 3.5, 20 MHz; 5 = Full; 6 = ac Amp OFF) [V] |
| – | 148 | 1 | [?] | `0` |
| `Q0` | 149 | 2 | Interruttori sorgenti | cifra 0: bit 0 I on, bit 1 PhiX on; cifra 1: bit 0 "Ib to zero", bit 1 "Vb to zero", bit 3 "Phib to zero" [V] |
| `O0` | 151 | 1 | Integrator Reset | `1` attivo [V] |
| `P0` | 152 | 12 | Impulsi di calibrazione | cifre 1–2 durata (0x19 = 25 µs), 5–6 tempo fra impulsi, ultime 2 modo impulsi [I, punto 9 eseguito in modo confuso] |

## 5. Dump `z` (canale 1, fine della seconda cattura)

```
0780280 0 02D80 A9A 762 005 1D8024 77B 6646 80D 6466646 00 F C FFFFFFFFFFFF 800 2A700 864 60 0 00644000F1 000F303 60099F00 00000001 0 007C7C7C04 1 0000…0 744 34 0 00 0 119000100000
   a    b   c   Io?  e   f     g    h   ?    j     ?    m  n0 n1    ?        ?    q    r  ?  t      u        v0      v1       v2    v4     w         contatori U  S  ?  Q  O      P
```

## 6. Registro `a` (28 bit)

Valore di riposo sui tre canali: `0780280`.

| Bit | Funzione | Stato |
|---|---|---|
| 23 | Io Adjust | 1 = ON |
| 22 | Input Termination @ Amp | 1 = ON |
| 21 | Phib collegato | 0 = "disconnect" |
| 20 | Line Shunt | 1 = ON |
| 19 | PhiX collegato | 0 = "disconnect" [I]; SQUIDViewer lo abbassa anche durante le scritture di `P` |
| 18 | Ext. Flux Termination | 1 = ON |
| 16, 15 | Ext. Flux @ FLL | 00 OFF, 11 = 2,0 kΩ, 01 = 2,5 kΩ, 10 = 10 kΩ (bit 16, bit 15) |
| 13 | Out Coupling | 1 = AC |
| 12 | SQUID Dummy | 1 = ON |
| 11, 10 | Ext. Flux @ Amp | 00 OFF, 11 = 2,0 kΩ, 01 = 2,5 kΩ, 10 = 10 kΩ |
| 9 | Input Termination @ FLL | 1 = ON |
| 8 | Segno SQUID gain | 1 = negativo |
| 7 | Segno Amp gain | 1 = positivo |
| 3, 2 | RfX @ Amp | 01 OFF, 11 = 2,5 kΩ, 10 = 10 kΩ |
| 1, 0 | RfX @ FLL | 01 OFF, 11 = 2,5 kΩ, 10 = 10 kΩ |

Nota: a riposo i bit 3–0 valgono `0000`, mentre selezionando "OFF" dal menu SQUIDViewer scrive `01`. Non so se i due stati siano equivalenti. [?]

## 7. Sequenze di SQUIDViewer

- **Avvio**: sonde `#`, broadcast `X`, `T8` agli indirizzi 00–03, poi per ogni canale `z8` e `x9, xC, xD, xE, xF`.
- **A ogni modifica**: scrittura → `|0AC` → `x9` → `z8` → `x8, x9, xA, xB` su tutti i canali.
- **Caricamento di un setup**, per ogni canale: `O0 1`, `a8`, `P`, `a`, `b`, `c`, `f`, `j`, `m`, `n0`, `n1`, `q`, `r`, `t`, `u`, `v0`, `v1`, `v2`, `v4`, `w`, `S`, `Q`, `O0 0`, `P`. Non scrive Io, IoTC, Vo, VoTC, AC gain. [V]

## 8. Non coperto

- Io (registro alla posizione 13), Source Mode, Sleep Mode, PWM, Junction Heater e pulsante Heat: non toccati.
- Phio, Bias Mode e le voci "n/a" dei file `.stp`: non presenti su questo modello.
- Formula della frequenza base dei generatori.
- Campi marcati [?] nel dump.
- Nessun comando è stato ancora inviato da uno script: la ricostruzione viene solo dall'osservazione di SQUIDViewer.
