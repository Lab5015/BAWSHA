# BAUSCIA monitor: guida d'uso

Pagina web per controllare i dati BAW (file `.gw` giornalieri): qualità dei dati giorno per giorno
(**Data quality**) e ricerca di segnali su un periodo qualsiasi (**Analysis**).

## Aprirlo

Il monitor gira su `bauscia-work-01.mib.infn.it` alla porta 8050 e risponde solo in locale, quindi
dal tuo computer serve un inoltro della porta:

- **VS Code** collegato alla macchina (Remote-SSH): nella scheda *Ports* aggiungi `8050`, poi apri
  <http://localhost:8050>;
- **terminale**: `ssh -L 8050:localhost:8050 <utente>@bauscia-work-01.mib.infn.it`, poi apri
  <http://localhost:8050> finché la connessione resta aperta.

Dietro la pagina girano un server web e un demone che tiene in cache i risultati. Li avvia e li ferma
chi gestisce la macchina. Se la pagina non si apre, o in alto compare "server not reachable",
avvisa chi la gestisce (Leonardo, purtroppo).

Il link nella barra degli indirizzi contiene scheda, giorni, periodo ed evento: si può mandare a un
collega, che vede la stessa cosa.

## La pagina

- **A sinistra**: la lista dei giorni (file chiusi) e il V<sub>Φ</sub> degli SQUID. Il numero accanto al
  giorno indica quanti toni sono in cache; il trattino vuol dire che il giorno non è in cache.
- **In alto**: i giorni o il periodo che stai guardando, con le temperature della mixing chamber e
  della cold plate (da Grafana).
- Le parti in grigio non contano per la scheda aperta (ad es. la lista dei giorni in Analysis), ma
  si possono comunque usare.

## Data quality (i giorni spuntati a sinistra)

Spunta i giorni, anche non consecutivi, e premi *Show selected*. All'apertura sono selezionati gli
ultimi 2 giorni.

| Scheda | Cosa mostra |
|---|---|
| Overview | per ogni tono del cristallo scelto: PSD con fit lorentziano, RMS nel tempo, spettrogramma; un colore per giorno |
| PSD | PSD di tutta la selezione o a blocchi di N ore, con fit |
| Fit results | tabella dei fit della scheda PSD (righe rosse: fit non valido) |
| Coverage & timing | blocchi mancanti, buchi, salti indietro nel tempo dei file |
| RMS | salti e spike dell'RMS |
| Spectrogram | spettrogramma a fette di 10 min |

Le unità si scelgono fra V²/Hz e µΦ0/√Hz. Per il V<sub>Φ</sub> si usa la tabella di calibrazione;
puoi correggerlo a mano a sinistra (*Reset to table* per tornare indietro).

## Analysis (un periodo qualsiasi)

Scrivi l'inizio e la fine (ora di Roma) e premi *Apply*; *Last 24 h* va sulle ultime 24 ore di dati
chiusi. Il periodo può stare a cavallo di più file.

- **OF parameters**: i parametri del filtro ottimo. Il default li prende dal fit del giorno; con
  *load a config file…* puoi caricarne un file tuo (il formato è spiegato lì).
- **Summary table**: per ogni tono, le code delle distribuzioni (grezza e filtrata) e gli eventi del
  filtro ottimo sopra soglia. In rosso ciò che è sospetto. Un clic su una cella OF apre l'evento.
- **Rayleigh**: le distribuzioni confrontate con la Rayleigh. Un doppio clic su un riquadro mostra i
  campioni grezzi più forti.
- **Filtered (OF)**: gli eventi sopra soglia, uno per riquadro. Un clic apre l'evento.
- **Event inspector**: tutti i toni attorno a un istante. In alto la mappa di coincidenza di tutti i
  toni, sotto i toni del cristallo scelto.
  - Si apre sull'evento più forte del periodo; altrimenti scrivi un istante e premi *Show*.
  - Con la barra degli strumenti fai zoom e pan, con lo stesso asse dei tempi per tutti i riquadri.
  - Un clic seleziona un riquadro da esportare (PNG o txt); *Save all* esporta tutto in uno zip.
  - Un doppio clic su una riga della mappa passa al cristallo di quella riga.

## Cache e tempi

- Il demone tiene in cache gli ultimi 2 giorni chiusi. Su un giorno in cache le schede rispondono in
  un attimo.
- **Aggiungere un giorno**: spuntalo a sinistra e premi *Add selected to cache*. Ci vogliono circa
  4 minuti per giorno; la barra mostra l'avanzamento e *Stop* lo interrompe. Poi il giorno resta in
  cache per tutti, sia per Data quality sia per Analysis.
- Un giorno non in cache non compare nell'Overview (te lo dice il messaggio sopra i grafici). Le
  altre schede lo leggono dai file grezzi, ma più lentamente.
- La cache occupa circa 0.15 GB per giorno, con un limite di 20 GB: oltre il limite si cancellano da
  soli i giorni scritti meno di recente. L'occupazione è scritta sotto il tasto.
- L'Event inspector legge sempre i dati grezzi attorno all'istante: circa 15 s la prima volta.
- Il file del giorno in corso non si legge finché non è chiuso: i dati più recenti arrivano fino
  alla mezzanotte precedente.
