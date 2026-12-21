# Handoff – controllo da script dell'elettronica SQUID Magnicon XXF-1

Data: 27/11/2026. Lavoro svolto su un PC Windows 10 con SQUIDViewer v3.3.22; da proseguire su Linux.

## 1. Obiettivo

Scrivere script per il controllo automatico dell'elettronica SQUID Magnicon (3 canali XXF-1, SQUID a due stadi), senza passare da SQUIDViewer.

## 2. Stato

- **Fatto**: protocollo seriale ricostruito osservando il traffico USB di SQUIDViewer (due catture). Formato dei frame, checksum, lettura/scrittura e circa 25 registri con le scale sono in `protocollo_magnicon_xxf1.md`. Quel file è il riferimento tecnico: leggerlo per primo.
- **Non fatto**: nessun comando è mai stato inviato all'elettronica da uno script. Tutto ciò che è scritto qui sul lato Linux e l'esempio Python del §7 **non sono stati provati**.
- **Documentazione ufficiale**: il manuale XXF-1 (v3.3.21) non contiene le istruzioni di basso livello. Magnicon distribuisce ai clienti una libreria `magsv.dll` e un documento "Command List for SEL-1/XXF-1 SQUID Electronics" (area clienti protetta da password); non li abbiamo.

## 3. Hardware

| Voce | Valore |
|---|---|
| Canali | 3 × XXF-1, Board ID `1005-XXF-1-20MHz`, firmware 0.17 |
| Case / schede | 711 / 1309, 1310, 1311 (indirizzi `01`, `02`, `03`) |
| Bridge USB | FTDI FT232R (bcdDevice 0x0600), **VID 0x0403, PID 0xC7A1** (PID personalizzato Magnicon), seriale `MA000001` |
| Endpoint | bulk IN 0x81, bulk OUT 0x02, pacchetti da 64 byte |
| Seriale | 57600 baud, 7 bit dati, parità pari, 1 stop, nessun controllo di flusso |

In lettura ogni pacchetto USB da 64 byte del FT232R inizia con 2 byte di stato (`01 60`) da scartare. Se si usa il driver seriale del kernel o pyftdi, lo fanno loro.

## 4. Protocollo in breve

Dettagli e tabelle complete in `protocollo_magnicon_xxf1.md`.

- Comando: `<` + `AA` (canale, 2 cifre esadecimali) + lettera + sotto-indice (1 cifra; bit 3 = lettura) + dati esadecimali + checksum + `CR`.
- Risposta a una lettura: `>` + dati + checksum + `CR`. Conferma di scrittura: `|0AC` + `CR`.
- Checksum: somma dei codici ASCII di tutti i caratteri precedenti, modulo 256, 2 cifre esadecimali maiuscole.
- Tempi osservati: l'elettronica risponde in 5–40 ms. SQUIDViewer lascia circa 15 ms tra comandi consecutivi.
- Letture sicure per iniziare: `T8` (identificazione), `z8` (dump registri), `x8`…`xF` (ADC).

Esempi reali presi dalle catture:

| Inviato | Ricevuto | Significato |
|---|---|---|
| `<01T829` | `>31102C7051D001751` | identificazione canale 1 |
| `<01x84D` | `>2A6E7` | temperatura canale 1: (0x2A6 − 594) / 2 = 42,0 °C |
| `<01c0005B037` | `\|0AC` | Ib canale 1 = 1 µA |
| `<01b0160` | `\|0AC` | canale 1 in FLL |
| `<01a836` | `>0780285AC` | lettura del registro `a` |

## 5. Stato in cui è rimasta l'elettronica

Il setup ricaricato a fine sessione (`Run11\preClaude.stp`, copia in `dati/setup_esempio/`) era stato salvato **dopo** la prima cattura, quindi contiene valori di prova:

| Canale | Parametro | Ora | Prima delle catture |
|---|---|---|---|
| 1 | Ib | 8 µA | 9,55 µA |
| 1 | Vb | 2 µV | 105 µV |
| 2 | Ib | 1 µA | 9,17 µA |

Il canale 3 è invariato. I setup di lavoro più recenti sul PC Windows sono in `Desktop\Measurement_data\Run 12\` (26/11/2026, non copiati qui).

## 6. Passaggio a Linux (non provato)

Il PID personalizzato fa sì che `ftdi_sio` non si agganci da solo. Due strade:

**A. Driver seriale del kernel**, poi `/dev/ttyUSBx` con pyserial:

```bash
sudo modprobe ftdi_sio
echo 0403 c7a1 | sudo tee /sys/bus/usb-serial/drivers/ftdi_sio/new_id
```

Per renderlo permanente, regola udev (ad esempio `/etc/udev/rules.d/99-magnicon.rules`):

```
ACTION=="add", ATTRS{idVendor}=="0403", ATTRS{idProduct}=="c7a1", RUN+="/sbin/modprobe ftdi_sio", RUN+="/bin/sh -c 'echo 0403 c7a1 > /sys/bus/usb-serial/drivers/ftdi_sio/new_id'", MODE="0660", GROUP="dialout"
```

**B. pyftdi / libftdi** in spazio utente, registrando il PID personalizzato (`pyftdi.ftdi.Ftdi.add_custom_product`).

In entrambi i casi impostare 57600 7E1. Conviene abbassare il latency timer FTDI (default 16 ms) se si vogliono scambi rapidi.

Per rianalizzare le catture su Linux:

```bash
tshark -r dati/cattura2.pcap -Y '(usb.endpoint_address==0x02 && usb.data_len>0) || (usb.endpoint_address==0x81 && usb.data_len>2)' -T fields -e frame.time_epoch -e usb.endpoint_address -e usb.capdata
```

## 7. Esempio Python di partenza (non provato)

```python
import serial  # pyserial

def checksum(s: str) -> str:
    return f"{sum(s.encode('ascii')) & 0xFF:02X}"

def frame(channel: int, letter: str, sub: int, data: str = "") -> bytes:
    body = f"<{channel:02X}{letter}{sub:X}{data}"
    return (body + checksum(body) + "\r").encode("ascii")

def query(port, channel, letter, sub=8, data=""):
    port.reset_input_buffer()
    port.write(frame(channel, letter, sub, data))
    raw = port.read_until(b"\r").decode("ascii").rstrip("\r")
    if not raw or checksum(raw[:-2]) != raw[-2:]:
        raise IOError(f"risposta non valida: {raw!r}")
    return raw[0], raw[1:-2]          # ('>' o '|', dati)

port = serial.Serial("/dev/ttyUSB0", 57600, bytesize=7, parity="E", stopbits=1, timeout=0.5)
kind, ident = query(port, 1, "T")     # atteso: '>', '31102C7051D0017'
kind, adc = query(port, 1, "x", 8)    # temperatura
print(ident, (int(adc, 16) - 594) / 2, "°C")
```

Controlli di coerenza per `frame`: `frame(1, "T", 8)` deve dare `<01T829\r`, `frame(1, "c", 0, "005B0")` deve dare `<01c0005B037\r`.

## 8. Prossimi passi suggeriti

1. Collegare l'elettronica alla macchina Linux e verificare solo le letture (`T8`, `z8`, `x8`…`xF`) su tutti e tre i canali.
2. Confrontare il dump `z8` con i valori di un setup noto (i file `.stp` sono testo leggibile).
3. Provare una scrittura innocua e reversibile, ad esempio SQUID Dummy (bit 12 di `a`) o Digital Aux (`t`), rileggendo con `z8`.
4. Solo dopo passare a Ib, Vb, Phib, I, PhiX, verificando le scale con più punti.
5. Costruire la libreria: decodifica del dump in un dizionario di parametri, funzioni di set con rilettura, caricamento di un file `.stp`.

## 9. Avvertenze

- **Un solo programma alla volta** può tenere aperta la porta: chiudere SQUIDViewer sul PC Windows, o scollegare da lì l'USB.
- **Io**: SQUIDViewer avvisa che un valore sbagliato può compromettere il punto di lavoro e le prestazioni del sensore. Il registro (posizione 13 del dump, comando probabilmente `d`) non è mai stato scritto né verificato.
- **Heater**: PWM, Junction Heater e pulsante Heat non sono mai stati azionati. Il registro `u` contiene tempo e opzioni; il comando che avvia il riscaldamento è sconosciuto.
- **Source Mode**: richiede il cambio dei DIP switch sulla scheda; non toccato.
- **Scritture del registro `a`**: è un unico registro a 28 bit con 15 interruttori. Per cambiarne uno bisogna leggere (`a8`), modificare il bit e riscrivere tutto.
- **Scale**: ricavate da 2–5 punti ciascuna, quindi approssimate.
- **Risposte di errore**: non ne abbiamo mai vista una; il formato è ignoto.

## 10. Punti aperti

- Circa 30 cifre del dump su 165 non sono mai cambiate (posizioni 31–34, 38–44, 49–63, 72–73, 148).
- Formula della frequenza base dei generatori (`v0`): noti solo i codici per 10, 20 e 22,131 Hz.
- Registro `P` (impulsi di calibrazione) mappato solo in parte.
- Bit 3–0 di `a` (RfX): a riposo valgono `0000`, ma scegliendo "OFF" dal menu SQUIDViewer scrive `01` per ciascuna coppia. Equivalenza non verificata.
- Significato di `x9`, del broadcast `<FFX0320` e dei frame `#…` all'avvio.
- SQUIDViewer ha una funzione "Remote" (TCP, porta 54242, disattivata) mai esplorata.

## 11. Contenuto della cartella

| File | Contenuto |
|---|---|
| `HANDOFF.md` | questo documento |
| `protocollo_magnicon_xxf1.md` | riferimento del protocollo: comandi, registri, scale, mappa di `a`, sequenze |
| `dati/cattura1.pcap` | cattura USB (USBPcap): avvio di SQUIDViewer, poi Ib, Vb, Dummy, modo |
| `dati/cattura1_transcript.txt` | traffico decodificato (tempo relativo in secondi) |
| `dati/cattura2.pcap` | cattura USB: tutti i parametri uno alla volta, poi caricamento di un setup |
| `dati/cattura2_transcript.txt` | traffico decodificato (ora locale) |
| `dati/cattura2_eventi.txt` | ogni scrittura con l'azione che l'ha causata e la variazione nel dump (`[pos]vecchio>nuovo`) |
| `dati/cattura2_azioni.log` | registro con orario dei click automatici (dalle 12:06; prima di allora i click erano manuali) |
| `dati/setup_esempio/*.stp` | setup di SQUIDViewer in testo, utili come riferimento dei nomi e dei valori dei parametri |
| `dati/SQUIDViewer_Config.cfg` | configurazione di SQUIDViewer (baud rate, sezione Remote) |
| `dati/ftdibus.inf` | file INF del driver Windows con VID/PID |
| `strumenti/ui_automazione_squidviewer.ps1` | funzioni PowerShell usate per pilotare SQUIDViewer con click e istantanee |

Azioni manuali nella seconda cattura (11:57–12:05, senza registro): Phib 0/10/20, Phib disconnect, Ib/Vb/Phib a zero (prima a mano, poi con gli interruttori), I 0/10/20, I range, PhiX 0/5/10, PhiX disconnect, I on/off, PhiX on/off, impulsi (eseguito in modo confuso), Rf @ FLL tutte le voci.
