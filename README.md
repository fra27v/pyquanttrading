# pyquanttrading
Trading system in python with neural networks and other quantitative methods

## Collector M1 con IB Gateway

Il collector scarica barre storiche di un minuto per un singolo contratto IBKR. Richiede separatamente `TRADES`, `BID` e `ASK`, poi li allinea per minuto UTC. Il volume proviene dagli scambi. Il programma legge dati storici e non invia ordini.

### Preparazione

1. Usare Python 3.11 o successivo e scaricare il pacchetto ufficiale [TWS API](https://interactivebrokers.github.io/), utilizzato anche da IB Gateway.
2. Nella cartella `source/pythonclient` del pacchetto eseguire `python -m pip install .`. Usare lo stesso interprete Python per il collector.
3. Avviare IB Gateway sullo stesso computer, accedere e controllare **Configure → Settings → API → Settings → Socket port**. Il programma usa `127.0.0.1` e parte dalla porta **4002** (paper). Per una sessione live la porta abituale è **4001**. Se il valore configurato è diverso, passarlo con `--porta`. Non occorrono credenziali nel codice.
4. Dalla radice del repository eseguire i comandi seguenti. I test sono offline e funzionano anche senza `ibapi`.

```bash
python -m unittest -v
python collector.py scarica --help
```

### Prima prova sul Micro Nasdaq-100

```bash
python collector.py scarica MNQ_202703 --dal 2026-12-18 --al 2026-12-18 --out dati/nasdaq
python collector.py verifica dati/nasdaq
```

Controllare i conteggi dei tre flussi e le anomalie in `dati/nasdaq/report.json`. Aprire `dati/nasdaq/m1.csv` per ispezionare i prezzi. Il comando `verifica` opera offline e controlla integrità del file, schema, identificativo, ordine dei minuti e conteggi. Un esito positivo non garantisce la copertura di tutta la seduta.

Per provare lo stesso codice su Micro Gold cambiano solo la chiave e la cartella.

```bash
python collector.py scarica MGC_202702 --dal 2026-12-18 --al 2026-12-18 --out dati/oro
python collector.py verifica dati/oro
```

### Strumenti e intervalli

- Aggiungere una riga a [strumenti.csv](strumenti.csv) o passare `--catalogo strumenti.local.csv`. Usare una chiave `id` univoca. Verificare con IBKR `conid`, `exchange`, `sec_type` e `currency`. Il programma usa questi quattro campi per la richiesta. `root` e `month` sono etichette locali. Per gli strumenti senza scadenza lasciare vuoto `month`.
- Usare un contratto specifico per ogni scadenza. Il collector non esegue il rollover. Le date UTC sono incluse ed entrambe devono riferirsi a giorni già terminati. Si richiedono anche dati fuori dall'orario regolare.
- Per richiedere solo le quotazioni usare `--flussi BID,ASK`. Per i soli scambi usare `--flussi TRADES`. Disponibilità e permessi dipendono dallo strumento e dalla sessione. I campi assenti restano vuoti.
- Per importare offline un pacchetto JSON Last nel formato del collector usare `python collector.py importa MNQ_202703 --json file.json --dal 2026-12-18 --al 2026-12-18 --out dati/import`. Il pacchetto deve contenere `instrument` con i campi del catalogo e `conid` numerico, e `data` con `source="Last"`, `chart_step=60` e vettori `time`, `open`, `high`, `low`, `close`, `volume`. I tempi devono includere il fuso orario.

### Output

| Campo o file | Contenuto |
|---|---|
| `m1.csv` | Una riga per minuto osservato, in ordine crescente |
| `ts`, `time_utc` | Inizio minuto in secondi Unix e in ISO 8601 UTC |
| `trade_o` … `trade_c`, `volume` | Apertura, massimo, minimo, chiusura e volume riportato dal broker |
| `bid_o` … `bid_c`, `ask_o` … `ask_c` | Due serie distinte di quotazioni, senza profondità del book |
| `flags` | Flussi assenti, OHLC incoerenti, volume assente e lati incrociati all'apertura o alla chiusura |
| `report.json` | Intervallo, conteggi, lacune e impronta SHA-256 del CSV |
| `job.json`, `blocchi/` | Parametri del download e dati per la ripresa |

Se manca ogni flusso per un minuto non si genera una barra. Il rapporto evidenzia i minuti interni mancanti e i margini prima e dopo le osservazioni. Controllare le pause previste dal calendario di borsa. Gli estremi del bid e dell'ask possono essere raggiunti in momenti diversi. Un volume pari a zero si distingue da un volume assente.

### Se il download si interrompe

- Verificare la porta di IB Gateway e, in caso di conflitto, scegliere un client ID libero con `--client 72`. Un errore sui dati richiede di controllare il messaggio IBKR, le autorizzazioni, il contratto e le date.
- I blocchi riusciti sono salvati per flusso. Un flusso richiesto vuoto arresta il download, anche in un intervallo interamente festivo. Rilanciare lo stesso comando per riprendere. L'assenza di `report.json` indica un lavoro incompleto.
- Una cartella completa viene verificata e riusata. Per scaricare nuovamente o per cambiare richiesta usare una cartella nuova. Non eseguire due processi sulla stessa cartella.
- Conservare dati di mercato e configurazioni personali fuori dal controllo di versione. La cartella `dati/` è ignorata da Git.

Documentazione IBKR sulle [barre storiche](https://www.interactivebrokers.com/docs/tws-api/doc/md/historical-bars), sui [limiti](https://www.interactivebrokers.com/docs/tws-api/doc/md/market-data-limitations) e sui [future scaduti](https://www.interactivebrokers.com/docs/tws-api/contracts/futures).
