# API del motore unico

La pagina `/` gestisce date fisse/flessibili e sola andata/A/R. `/classic`
e `/weekends` reindirizzano a `/`. Nessuna modalità usa un secondo motore.

## Pianifica e avvia

- `POST /api/search/plan`: valida e restituisce `request` normalizzata e `plan`.
- `POST /api/search/jobs`: avvia la stessa richiesta; `202 {"id":"..."}`.
- `GET /api/search/jobs/<id>`: stato, risultati e calendario dei minimi.
- `POST /api/search/jobs/<id>/cancel`: ferma dopo la richiesta in corso.
- `POST /api/search/jobs/<id>/resume`: riprende dal progresso salvato.
- `POST /api/search/jobs/<id>/results/<result_id>/recheck`: prezzi freschi degli stessi voli.
- `POST /api/search/jobs/<id>/results/<result_id>/price-insights/legs`: andamento
  dei prezzi di Google per andata e ritorno, separatamente (vedi sotto).

Tutti gli indirizzi `/api/flexible/*` corrispondenti sono alias sullo stesso
manager, database, worker e limitatore.

### Esempio Weekend

```json
{
  "trip_type": "round_trip",
  "date_mode": "flexible",
  "origins": ["VCE", "TSF"],
  "destinations": [],
  "start_date": "2026-10-01",
  "end_date": "2026-12-31",
  "departure_days": [4],
  "return_days": [6],
  "departure_min": "18:00",
  "departure_max": "23:59",
  "return_min": "18:00",
  "return_max": "23:59",
  "min_nights": 2,
  "max_nights": 2,
  "budget": 100,
  "max_stops": 0,
  "final_arrival_max": "23:59"
}
```

### Esempio sola andata su data fissa

```json
{
  "trip_type": "one_way",
  "date_mode": "fixed",
  "origins": ["FCO", "CIA"],
  "destinations": ["MXP", "BGY"],
  "start_date": "2026-10-01",
  "departure_min": "00:00",
  "departure_max": "23:59",
  "budget": 150
}
```

Una sola andata fissa non richiede `end_date`. Le altre modalità richiedono
inizio e fine. Date passate, periodo invertito o oltre un anno sono rifiutati.
In date fisse i vincoli su giorni della settimana e notti non si applicano.
In flessibile il ritorno deve stare entro `end_date`.

## Parametri

| Campo | Significato |
| --- | --- |
| `trip_type` | `round_trip` (default) o `one_way` |
| `date_mode` | `flexible` (default) o `fixed` |
| `origins` | Lista o stringa di codici IATA, 1–10, default VCE+TSF |
| `destinations` | Lista/stringa IATA, massimo 200; vuoto = Ovunque |
| `destination_set` | Per Ovunque: `real` (default), `europe-short`, `europe-wide`, `sun`, `city-break`, `long-haul` |
| `start_date`, `end_date` | ISO YYYY-MM-DD, date esatte o estremi del periodo |
| `departure_days`, `return_days` | Giorni da 0=lunedì a 6=domenica; default venerdì/domenica |
| `min_nights`, `max_nights` | 0–30 notti di calendario, default 2; 0 = stesso giorno |
| `departure_min/max`, `return_min/max` | HH:MM inclusivi; default 18:00–23:59 |
| `departure_arrival_min/max`, `return_arrival_min/max` | Finestra locale di arrivo, default 00:00–23:59; ammette un giorno successivo |
| `final_arrival_max` | HH:MM: termine entro il giorno del ritorno, o di partenza per sola andata |
| `budget` | Massimo totale EUR per tutti i viaggiatori, 1–100000; default 100 |
| `adults`, `children`, `infants` | Default 1/0/0. Massimo 9 in totale; neonati in braccio non più degli adulti |
| `seat` | `economy`, `premium-economy`, `business`, `first` |
| `baggage` | `base`, `cabin`, `checked`: filtro Google per persone con posto |
| `exclude_basic_economy` | Booleano; filtro inviato a Google |
| `airline_mode` | `all` oppure `low_cost`, selezione esplicita di codici |
| `airlines` | Lista/stringa di codici IATA di due caratteri; filtro su ogni segmento |
| `max_stops` | 0–3, default 0 |
| `allow_self_transfer` | Default false; esclude gli scali che Google segnala come self-transfer |
| `allow_airport_change` | Default false; preferenza separata per cambio aeroporto nello scalo |
| `schengen_transfers_only` | Default false; ogni aeroporto di coincidenza deve appartenere a un paese Schengen |
| `min_layover_minutes`, `max_layover_minutes` | 0–4320, default 0/4320; calcolati in UTC |
| `departure_duration_min/max`, `return_duration_min/max` | Minuti complessivi incluse coincidenze; default 0/4320 |
| `return_airport` | `same` o `group`: stesso aeroporto o qualsiasi origine selezionata |
| `return_departure` | `same` o `group`: stesso arrivo o qualsiasi destinazione esplicita; gruppo non consentito in Ovunque |
| `min_destination_hours` | 0–720; minimo fra arrivo e ripartenza, default 0 |

Gli orari sono locali all’aeroporto. Durate e coincidenze vengono calcolate
in UTC per rispettare fusi orari e cambio dell’ora. Un orario locale ambiguo
o inesistente viene escluso. Un codice sconosciuto invalida l’intero gruppo,
anziché essere ignorato silenziosamente.

## Piano

`date_pairs` contiene `[andata, ritorno]`; in sola andata `ritorno` è null.
`destinations`, `candidate_count`, `coverage` descrivono il bacino.
`combinations` conta date × rotte. `distinct_searches` conta le tratte
(rotta e giorno) che possono essere quotate; `searches_upper_bound` è il
massimo di richieste a Google: ogni richiesta porta fino a
`airports_per_search` aeroporti per lato (10 per i voli diretti, 1 con
scali) e i ritorni si chiedono solo dove un’andata rientra nel budget. Con
scali e più di 10 rotte `direct_first` è true: una prima passata cerca i
diretti a gruppi, la seconda aggiunge le coincidenze. `estimated_minutes` stima intervallo e tempo di risposta; i retry si
aggiungono.

Più di 50000 combinazioni o 100000 controlli possibili viene rifiutato prima
della scansione. Non ci sono tagli silenziosi. La copertura Ovunque parte dai
cataloghi disponibili e non è esaustiva. Con un’origine priva di catalogo,
il bacino generale è solo un insieme di candidati da verificare live.

## Avanzamento, risultati e calendario

Gli stati sono `running`, `cancelling`, `cancelled`, `blocked`, `interrupted`,
`complete`. `completed` e `total` sono in richieste (i ritorni non necessari
contano come fatti); `eta_seconds` è il tempo residuo stimato sul ritmo
misurato, null prima delle prime richieste. `price` è sempre la somma dei due
voli mostrati. Se un solo biglietto A/R con la stessa andata costa meno,
`round_trip_from` riporta quel prezzo "da": è solo un'indicazione, perché il
ritorno che comprende può essere un altro. La risposta include `current`, `issues`,
`empty_searches`, `unverified`, `result_count` e `results` (pagine da 50).
Parametri GET: `offset` e `sort=price|useful|duration|departure|deal`.

La consultazione ammette anche filtri sui soli risultati salvati:
`max_price` (totale EUR), `min_hours`, `origin`, `destination` (uno o più IATA
separati da virgole, ad esempio `LGW,LTN,STN` per Londra), `airline`
(codice IATA, deve coincidere su ogni segmento), `home_before` (HH:MM entro
il giorno di partenza del ritorno), `exclude` (destinazioni IATA separate
da virgole) e `deal` (`low`: solo prezzi bassi secondo Google; `not_high`:
bassi o nella norma; esclude i viaggi senza un giudizio di Google verificato). Nessuno di questi parametri avvia chiamate a Google. Numeri non
finiti, negativi, codici e orari malformati restituiscono 400.

`result_count` resta il totale disponibile; `filtered_count` conta i viaggi
dopo i filtri. `facets` elenca origini, destinazioni e compagnie del bacino
completo. `groups` contiene una voce per città di destinazione con `city`,
`destinations` (aeroporti della città trovati), `destination` (gli stessi codici
separati da virgole, pronti per il filtro), `count`, `cheapest` (riepilogo più
economico) e `featured` (primo viaggio secondo l'ordinamento scelto). `airports`
mappa i codici a città e nome nella lingua della richiesta e a `country` (ISO 3166-1
alpha-2 minuscolo, per la bandiera in `static/flags/<country>.png`) (snapshot Wikidata in
`flightcore/data/airport_names_it.json` e `airport_names_en.json`, rigenerabili con
`python -m flightcore.airport_names`).

`GET /api/search/jobs/<id>/export.pdf` restituisce gli stessi risultati come PDF
da scaricare (`voli-weekend.pdf`, in inglese `weekend-flights.pdf`): una pagina di sintesi con una riga per città
e poi, per ogni città, i `per_city` voli più economici (da 1 in su, predefinito 3; prima uno per
weekend diverso, poi gli altri) con orari, compagnia, prezzo,
ore sul posto e link a Google Flights. Accetta gli stessi filtri della
consultazione (non `sort`/`offset`) e non chiama Google. La pagina chiede
`per_city` a ogni download.

`recommendations` contiene `cheapest` e, quando disponibili, `longest` e
`balanced`. Il compromesso richiede più tempo del più economico, non oltre
il maggiore tra 20 EUR e il 50% del suo prezzo in più, e al massimo 3 EUR
per ora guadagnata. Vince il costo per ora a destinazione più basso. Include
`extra_price` e `extra_minutes`; è assente quando non ci sono alternative
adatte. I cambi di aeroporto a destinazione sono esclusi dal confronto
del tempo. In sola andata compare solo `cheapest`.

Gruppi, suggerimenti e calendario sono calcolati dopo i filtri, su tutte le
pagine. `focus=<result_id>` restituisce la pagina contenente il suggerimento;
`focused_id` è null se il viaggio è stato escluso o rimosso. `offset` nella
risposta è quello effettivo, limitato all'ultima pagina esistente.

Un viaggio espone `price`, `currency`, `outbound`, `inbound`, `nights`,
`useful_minutes`, `checked_at`, `needs_recheck`, `ticketing`, `verification`.
Per sola andata `inbound`, `nights` e `useful_minutes` sono null.
Per A/R il totale è la somma di due biglietti di sola andata.
Le tratte includono segmenti con identità dei voli, aeroporti, orari e prezzo.

`calendar` aggrega i risultati validi che superano i filtri, prima della paginazione:
`{date, return_date, price}`. Una data mancante non dimostra indisponibilità.
Il calendario non esegue ulteriori ricerche e riflette anche i ricontrolli.

`destination_airport_change` segnala un arrivo diverso dall’aeroporto di
ripartenza. Il prezzo non include il trasporto a terra; `useful_minutes`
misura solo il tempo fra i due voli, senza sottrarre quel trasferimento.

`google_live` attesta una quotazione osservata su Google, non la disponibilità
diretta della compagnia. `airline_verified` è false. Bagagli/classe sono
filtri del confronto; sconti di abbonamenti personali non vengono applicati.

## Andamento dei prezzi di Google

Dopo la ricerca, prima del confronto con il biglietto A/R, il worker chiede a
Google l'andamento dei prezzi (Price Insights) di ogni tratta e coppia di date:
prima il viaggio più economico di ogni destinazione, poi le altre date e origini
allo stesso prezzo, poi le date più economiche delle altre tratte e infine il
resto per prezzo, al massimo 150 richieste (2 insieme), con la stessa gestione di errori, blocchi e
ritmo delle altre richieste. Google lo pubblica nello slot 5 del blocco `ds:1`
solo per una ricerca senza fasce orarie, senza "nascondi biglietti separati" e
senza bagagli: la richiesta porta solo aeroporti, date, viaggiatori, classe,
valuta, scali massimi ed esclusione della tariffa base. Con bagaglio incluso
nel prezzo non si chiede nulla. Le risposte restano nel lavoro e, per un'ora,
nella memoria del processo.

Ogni viaggio espone `price_insight`. Con `status: "available"` contiene il
giudizio di Google: `level` (`low`, `typical`, `high`), `price` (il prezzo
valutato da Google), `typical`, `low`–`high` (fascia abituale), `difference`
(quanto in meno del solito, solo se Google lo dichiara, altrimenti null) e
`checked_at`. Il giudizio vale per il viaggio solo se tutte queste condizioni
sono vere:

1. andata e ritorno usano gli stessi aeroporti (un unico biglietto A/R
   possibile); in sola andata è la ricerca del singolo volo;
2. la risposta di Google riguarda gli stessi aeroporti (slot 1) e le stesse
   date (token dello slot 12);
3. il volo di andata del viaggio è tra i risultati A/R di Google;
4. il prezzo di Google per quel volo, il prezzo attuale della ricerca secondo
   Google e il prezzo del viaggio coincidono.

Altrimenti `status` è `unavailable` e `reason` spiega perché: `pending`
(richiesta in corso), `not_checked` (oltre il limite o Google non ha
risposto), `no_data` (Google non pubblica l'andamento per questa ricerca),
`baggage`, `route` (aeroporti diversi fra andata e ritorno), `mismatch`
(risposta per altri aeroporti o date), `flight_not_found`, `price_differs`.
Nessun livello viene mai stimato. Quando Google ha risposto, `google` riporta
comunque i suoi dati sulla ricerca (non sul viaggio) e, per `price_differs`,
`google_price_of_flights`. I viaggi della pagina visibile includono anche
`history`: punti `[millisecondi UTC, prezzo]` della cronologia di Google
(circa due mesi, uno al giorno). Lo stesso `price_insight`, senza cronologia,
compare in `groups[].cheapest`.

`sort=deal` ordina per livello di Google (basso, nella norma, alto, poi i
viaggi senza giudizio), poi per risparmio rispetto al prezzo abituale di
Google, poi per prezzo.

`POST .../price-insights/legs` chiede a Google l'andamento di andata e ritorno
come due ricerche di sola andata e risponde `{"outbound": ..., "inbound": ...}`
con la stessa forma di `price_insight` e la cronologia. Le risposte restano
nel lavoro: una seconda richiesta non chiama Google. 503 se Google blocca.

## Ricontrollo e ripresa

Il ricontrollo cerca lo stesso numero volo, aeroporti, date e orari su una o
due tratte secondo il viaggio. Risponde `confirmed` con `result` e
`price_changed`, oppure `not_confirmed` / `outside_filters`; i risultati non
confermati sono esclusi dalle pagine successive. Gli errori di rete non
rimuovono un prezzo precedente come se fosse certamente indisponibile.

Il database locale è `.cache/weekends.sqlite3`. I lavori della versione
precedente si caricano con i nuovi campi ai valori di default. Il riavvio
richiede Riprendi. C’è un solo worker per processo per tutte le modalità.

Al massimo 2 richieste a Google sono in corso insieme, ciascuna sulla sua
connessione e con 0,3 secondi di pausa dopo ogni sua risposta, e non partono
più di 4 richieste al secondo in tutto. `FLIGHT_FINDER_GOOGLE_CONCURRENCY`
(1–3; 1 = seriale), `FLIGHT_FINDER_GOOGLE_MAX_RATE` (0,1–10 al secondo) e
`FLIGHT_FINDER_GOOGLE_INTERVAL` (0,3–10 secondi) li cambiano. Misurato il
16/12/2026: su 100 ricerche uguali 2 richieste insieme sono circa 2,5 volte più
veloci senza più errori, 3 non migliorano, con 5 Google risponde con la sua home
page invece dei risultati. Sulla ricerca completa (VCE+TSF, gennaio, ovunque) il
tempo reale è sceso da 68 a 35 minuti in una giornata normale: i periodi di
errori temporanei di Google restano il limite. In una giornata con molti errori
(16/12/2026 pomeriggio, 30-50% delle risposte) la stessa ricerca non si è
conclusa nemmeno in 75 minuti al ritmo della ricerca seriale.
Le richieste di un passaggio partono in anticipo (3 per richiesta in corso, così
una richiesta in attesa di riprovare non occupa una connessione) ma i risultati
si usano in ordine: il cursore salvato conta solo quelli usati, così Ferma e
Riprendi restano esatti (le richieste già partite oltre il cursore si rifanno).
Mentre si cerca un venerdì partono già le andate del successivo, e durante
l'andamento dei prezzi i confronti con il biglietto A/R: la stessa pagina chiesta
due volte insieme parte una sola volta, e una pagina presa in anticipo vale 15
minuti; ha un solo tentativo (se fallisce, la richiede il suo turno).

La frequenza si adatta alle risposte: se 8 delle ultime 20 sono errori di
Google si dimezza (al massimo ogni 5 secondi, non sotto 1 richiesta al secondo,
il ritmo della ricerca seriale); finché al massimo 3 delle ultime 20 falliscono
risale di 0,25 al secondo fino al limite. Se 14 delle ultime 20 prime richieste
di pagine non già in errore falliscono (errore di Google o pagina senza dati),
tutte le richieste aspettano 30 secondi: il 16/12/2026 le prime richieste
fallivano l'11% delle volte, il 50-90% nei periodi di errori di Google.
Una richiesta che Google continua a rifiutare (errore temporaneo dopo i 5
tentativi, o pagina senza dati due volte) si richiede dopo 30 e poi 60 secondi,
con gli stessi tentativi, mentre le altre del passaggio proseguono; solo se
fallisce ancora la ricerca si interrompe. Ferma durante l'attesa la chiude
subito.

Cache 5 minuti (15 per le pagine prese in anticipo); max 2 retry per errori di
rete; gli errori temporanei di Google si ritentano fino a 5 volte con attesa
crescente. Una pagina senza dati voli o non leggibile (Google, sotto carico,
risponde con la home page) si richiede una volta, fermando per 2 secondi tutte
le richieste; se si ripete, vale la richiesta differita descritta sopra. HTTP
403/429 ferma e attiva una pausa di 15 minuti. Una risposta sconosciuta non
equivale a zero voli.

Da un IP europeo Google chiede il consenso ai cookie. L'app rifiuta tutto una
volta e riusa i cookie salvati finché Google li accetta (al massimo 13 mesi).
Se Google mostra comunque la pagina di consenso, i cookie vengono rinnovati una
sola volta e la richiesta ripetuta; una seconda pagina di consenso, o un
rinnovo non riuscito, ferma la ricerca (`blocked`) con un messaggio esplicito.
La nuova pagina di consenso di Google, fatta in JavaScript, non si può
rifiutare in automatico: l'app non accetta mai al posto dell'utente. Una pagina
di consenso non vale mai come zero voli; il conteggio è in
`requests.consent_pages`.

Ogni lavoro registra in `metrics` l'ultima esecuzione: `seconds`,
`first_result_seconds`, durata delle fasi (`phases`) e richieste a Google
(`requests`: `http`, `google_retries`, `unreadable`, `network_retries`,
`blocked`, `http_errors`, `slow_downs`, `global_pauses`, `consent_pages`, `shared` = richieste
uguali servite da una sola, e `lowest_rate`, la frequenza più bassa raggiunta
dal processo).

Una ricerca A/R senza voli (Google risponde con una coppia di aeroporti per
tratta e date alternative) conta come zero voli, non come pagina illeggibile.

Errori HTTP: 400 parametri invalidi, 404 lavoro assente, 409 lavoro attivo o
ripresa non consentita, 503 ricontrollo o andamento delle tratte non disponibile.

## Indirizzi precedenti e utilità

`POST /api/search`, `/api/explore`, `/api/cheapest-dates` restano ingressi di
compatibilità ma avviano lo stesso worker. Restituiscono **202** con `id` e
`status_url`, non più offerte sincrone. Per i nuovi client usare direttamente
`/api/search/plan` e `/api/search/jobs`.

La traduzione supporta `origin/origins`, `destination/destinations`,
`departure_date`, `return_date`, `max_price`, `seat`, passeggeri, compagnie,
`direct_only`, `max_stops`, le vecchie finestre `*_time_min/max` e le rose di
destinazioni. Il vecchio calendario usa `from_date`, `to_date`, `trip_days`.
I minimi si leggono poi nel campo `calendar` del lavoro.

- `GET /api/airports?q=...`: autocomplete offline, codice/nome/alias italiani.
- `GET /api/health`: motore unico, librerie, intervallo e pausa residua.
- `DELETE /api/cache`: svuota la cache prezzi, conservando un blocco Google attivo.
- `POST /api/restart`: riavvia il portale (stesso processo, codice e pagine
  aggiornati). È il pulsante "Riavvia" in alto a destra; una ricerca in corso
  resta salvata e si riprende dopo.

## Lingua

Pagina, API e PDF parlano italiano o inglese. La lingua si sceglie con
`?lang=it|en` (ricordata nel cookie `lang` per un anno), altrimenti col cookie,
altrimenti con `Accept-Language`; il predefinito è l'italiano. Nella lingua
scelta arrivano i messaggi di errore, `issues`, `current`, le note del piano,
l'esito dei ricontrolli, i nomi di città e aeroporti e il PDF. I lavori salvano
i messaggi in italiano e li traducono a ogni lettura, quindi una ricerca avviata
in una lingua si può consultare nell'altra. Parametri, chiavi JSON e codici di
stato non cambiano.
