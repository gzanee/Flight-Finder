"""
Lingua dell'interfaccia: italiano (sorgente) e inglese.

La lingua di una richiesta arriva da ``?lang=``, dal cookie ``lang`` oppure da
``Accept-Language``; l'italiano resta il predefinito. Vive in una ContextVar,
cosi' nomi degli aeroporti, PDF e messaggi la leggono senza passarla ovunque.

I messaggi del motore nascono in italiano e alcuni restano salvati nei lavori
(``issues``, ``current``, esiti dei ricontrolli): li traduciamo all'uscita con
``translate``, che riconosce sia frasi fisse sia frasi con valori variabili.
"""

from __future__ import annotations

import re
from contextvars import ContextVar

LANGUAGES = ("it", "en")
DEFAULT = "it"
COOKIE = "lang"

_current: ContextVar[str] = ContextVar("lang", default=DEFAULT)


def get() -> str:
    return _current.get()


def set_language(language: str | None):
    """Imposta la lingua corrente; restituisce il token per ripristinarla."""
    return _current.set(language if language in LANGUAGES else DEFAULT)


def reset(token) -> None:
    _current.reset(token)


def pick(query: str | None, cookie: str | None, accept_language) -> str:
    """Query string, poi cookie, poi la prima lingua supportata del browser."""
    for value in (query, cookie):
        if value in LANGUAGES:
            return value
    if accept_language is not None:
        best = accept_language.best_match(LANGUAGES)
        if best:
            return best
    return DEFAULT


def tr(italian: str, english: str) -> str:
    """Testo nella lingua corrente, scritto accanto al punto in cui si usa."""
    return english if get() == "en" else italian


# Etichette che compaiono dentro i messaggi di validazione.
WORDS = {
    "Partenza": "Departure",
    "Destinazioni": "Destinations",
    "Prezzo massimo": "Maximum price",
    "Ore minime": "Minimum hours",
    "Voli per destinazione": "Flights per destination",
    "pagina": "page",
    "Durata scalo": "Layover duration",
}

# Frasi fisse del motore e dell'API.
PHRASES = {
    "Invia un oggetto JSON.": "Send a JSON object.",
    "Serve una destinazione per il calendario prezzi.": ("The price calendar needs a destination."),
    "Ricerca o risultato non trovato.": "Search or result not found.",
    "Riavvio in corso.": "Restarting.",
    "Cache prezzi svuotata.": "Price cache cleared.",
    "Codice aeroporto o compagnia non valido.": "Invalid airport or airline code.",
    "Orario di rientro non valido.": "Invalid return time.",
    "Gli orari devono avere formato HH:MM.": "Times must use the HH:MM format.",
    "Orario non valido.": "Invalid time.",
    "Indica inizio e fine del periodo di ricerca.": "Enter the start and end of the search period.",
    "Periodo non valido: date future, massimo un anno.": (
        "Invalid period: future dates, one year at most."
    ),
    "La fascia oraria deve stare nello stesso giorno.": "The time window must be within one day.",
    "Il minimo di notti supera il massimo.": "The minimum nights exceed the maximum.",
    "Massimo 9 viaggiatori.": "Nine travelers at most.",
    "Serve un adulto per ogni neonato in braccio.": "Each lap infant needs an adult.",
    "Budget non valido.": "Invalid budget.",
    "Il budget totale deve essere positivo e finito.": "The total budget must be positive.",
    "La durata minima supera quella massima.": "The minimum duration exceeds the maximum.",
    "Lo scalo minimo supera quello massimo.": "The minimum layover exceeds the maximum.",
    "Compagnie: usa codici IATA di due caratteri, es. FR, V7.": (
        "Airlines: use two-character IATA codes, e.g. FR, V7."
    ),
    "Gruppo di destinazioni non riconosciuto.": "Unknown destination group.",
    "Per ripartire da un altro aeroporto scegli un gruppo di destinazioni esplicito.": (
        "To fly back from another airport, choose explicit destinations."
    ),
    "Nessuna coppia di date rispetta giorni e notti scelti.": (
        "No pair of dates matches the chosen days and nights."
    ),
    "Nessuna destinazione candidata disponibile.": "No candidate destinations available.",
    "Riduci gli aeroporti o le date: troppi controlli di ritorno.": (
        "Reduce the airports or the dates: too many return checks."
    ),
    "Destinazioni indicate da te": "Destinations you chose",
    "Destinazioni candidate dai cataloghi delle rotte; copertura non esaustiva": (
        "Candidate destinations from the route catalogs; coverage is not exhaustive"
    ),
    "Gli orari da catalogo non confermano un volo. Solo offerte live complete nei risultati.": (
        "Catalog schedules do not confirm a flight. Results only include complete live offers."
    ),
    "Orario ambiguo o inesistente al cambio di ora.": (
        "Ambiguous or missing time at the clock change."
    ),
    "Orario locale inesistente.": "Local time does not exist.",
    "Una ricerca è già in corso: fermala prima di avviarne un altra.": (
        "A search is already running: stop it before starting another one."
    ),
    "Attendi che la ricerca attiva si fermi.": "Wait for the active search to stop.",
    "Ricerca già completata. Avviane una nuova per prezzi aggiornati.": (
        "Search already complete. Start a new one for updated prices."
    ),
    "Ricerca interrotta da un errore; il progresso è salvato.": (
        "Search interrupted by an error; progress is saved."
    ),
    "Server riavviato: premi Riprendi per continuare.": (
        "Server restarted: press Resume to continue."
    ),
    "Gli stessi voli non sono stati confermati con questi filtri. "
    "Il risultato precedente non è più valido.": (
        "The same flights were not confirmed with these filters. "
        "The previous result is no longer valid."
    ),
    "Il prezzo o gli orari non rispettano più i filtri.": (
        "The price or the times no longer match the filters."
    ),
    "Troppe risposte Google incomplete di seguito. Attendi due minuti e premi Riprendi.": (
        "Too many consecutive incomplete responses from Google. Wait two minutes and press Resume."
    ),
    "Google ha restituito dati incompleti. Tratta da verificare.": (
        "Google returned incomplete data. This route still needs to be checked."
    ),
    "Impossibile aprire la cache locale delle ricerche.": "Cannot open the local search cache.",
    "Un'altra ricerca sta già usando Google Flights. Riprova quando termina.": (
        "Another search is using Google Flights. Try again when it finishes."
    ),
    "Google limita le richieste. Ricerca fermata; riprova più tardi.": (
        "Google is rate limiting requests. Search stopped; try again later."
    ),
    "Connessione a Google non riuscita dopo vari tentativi. Puoi premere Riprendi.": (
        "Could not connect to Google after several attempts. You can press Resume."
    ),
    "Google ha limitato le richieste. Nessun tentativo automatico.": (
        "Google rate limited the requests. No automatic retry."
    ),
    "Google chiede il consenso ai cookie e non è stato possibile rifiutarlo "
    "automaticamente. Ricerca fermata: nessuna pagina è stata letta come zero voli.": (
        "Google is asking for cookie consent and it could not be rejected "
        "automatically. Search stopped: no page was read as zero flights."
    ),
    "Pagina Google senza dati voli: consenso, blocco o formato cambiato.": (
        "Google page without flight data: consent screen, block or changed format."
    ),
    "Google ha restituito un errore temporaneo anche dopo vari tentativi. Puoi premere Riprendi.": (
        "Google returned a temporary error even after several attempts. You can press Resume."
    ),
    "Risposta Google non riconosciuta: non equivale a zero voli.": (
        "Unrecognized Google response: this does not mean zero flights."
    ),
    # Gruppi di destinazioni (airports.DESTINATION_SETS).
    "Europa, voli brevi": "Europe, short flights",
    "Europa, elenco esteso": "Europe, extended list",
    "Mare e sole": "Sun and sea",
    "Weekend in citta'": "City breaks",
    "Lungo raggio": "Long haul",
    "Tutte le destinazioni servite": "All served destinations",
    "Aeroporto non identificato": "Unidentified airport",
}

# Frasi con valori: i gruppi nominati in ``WORDS`` o in ``PHRASES`` si traducono a loro volta.
PATTERNS = [
    (r"(?P<label>.+): indica un numero positivo\.", "{label}: enter a positive number."),
    (r"(?P<label>.+): serve un numero intero\.", "{label}: must be a whole number."),
    (
        r"(?P<label>.+): scegli un valore fra (?P<low>\S+) e (?P<high>\S+)\.",
        "{label}: choose a value between {low} and {high}.",
    ),
    (r"Seleziona almeno un giorno per (?P<label>.+)\.", "Select at least one day for {label}."),
    (
        r"(?P<label>.+): scegli da (?P<low>\d+) a (?P<high>\d+) aeroporti\.",
        "{label}: choose from {low} to {high} airports.",
    ),
    (
        r"(?P<label>.+): uno dei codici aeroporto non esiste\.",
        "{label}: one of the airport codes does not exist.",
    ),
    (r"Valore non valido per (?P<key>.+)\.", "Invalid value for {key}."),
    (r"(?P<key>.+) deve essere vero o falso\.", "{key} must be true or false."),
    (r"Gruppo di destinazioni: (?P<label>.+)", "Destination group: {label}"),
    (
        r"La ricerca genera (?P<count>[\d,.]+) combinazioni: massimo (?P<max>[\d,.]+)\. "
        r"Riduci il periodo, le destinazioni o l'intervallo di notti\.",
        "The search creates {count} combinations: {max} at most. "
        "Shorten the period, the destinations or the range of nights.",
    ),
    (
        r"Google vende i voli fino al (?P<date>\S+): le date successive non sono state cercate\.",
        "Google sells flights up to {date}: later dates were not searched.",
    ),
    (r"Google ha risposto HTTP (?P<code>\d+)\.", "Google answered HTTP {code}."),
    # Avanzamento (``current``): le parti si traducono una per una.
    (r"Voli diretti · (?P<rest>.+)", "Direct flights · {rest}"),
    (r"Con scalo · (?P<rest>.+)", "With stops · {rest}"),
    (r"Ritorno: (?P<rest>.+)", "Return: {rest}"),
    (r"Confronto con biglietto A/R: (?P<rest>.+)", "Comparing with a return ticket: {rest}"),
    (r"Andamento prezzi Google: (?P<rest>.+)", "Google price trends: {rest}"),
]
_PATTERNS = [(re.compile(pattern + r"\Z", re.S), template) for pattern, template in PATTERNS]


def translate(text, language: str | None = None):
    """Un messaggio del motore nella lingua richiesta; invariato se non e' noto."""
    if not isinstance(text, str) or (language or get()) != "en":
        return text
    if text in PHRASES:
        return PHRASES[text]
    if text in WORDS:
        return WORDS[text]
    for pattern, template in _PATTERNS:
        match = pattern.match(text)
        if match:
            parts = {key: translate(value, "en") for key, value in match.groupdict().items()}
            return template.format(**parts)
    return text
