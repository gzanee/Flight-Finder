"""
Destinazioni candidate da tabelle pubbliche delle rotte di un aeroporto.

Le rose di destinazioni in `airports.py` sono elenchi curati a mano: utili come
punto di partenza, ma non sanno nulla delle rotte vere. Se Ryanair apre domani
VCE-Riga, quell'elenco non se ne accorge.

Qui ricostruiamo una lista di candidati, in due passaggi:

1. la tabella "Airlines and destinations" della pagina Wikipedia dell'aeroporto
   da' i collegamenti alle destinazioni servite;
2. Wikidata (proprieta' P238) traduce ogni pagina nel suo codice IATA.

Il secondo passaggio non e' un dettaglio: indovinare il codice dal nome produce
errori gravi e silenziosi — "Athens International Airport" somiglia abbastanza a
un aeroporto indiano da far finire la ricerca a Bikaner. Wikidata da' il codice
ufficiale, oppure nessun codice.

Al primo uso dopo 24 ore aggiorniamo il catalogo, conservando anche le mete
gia' note per non perdere collegamenti stagionali o saltati durante l'estrazione.
Le fonti possono essere incomplete o obsolete: questa lista non prova che un
volo operi in una data specifica e non contiene disponibilita' o prezzi.
"""

from __future__ import annotations

import html as html_lib
import json
import logging
import re
import threading
import time
import urllib.parse
from pathlib import Path

logger = logging.getLogger(__name__)

WIKI_HTML = "https://en.wikipedia.org/api/rest_v1/page/html/{page}"
WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKIDATA_API = "https://www.wikidata.org/w/api.php"

CACHE_TTL_SECONDS = 24 * 3600
RETRY_SECONDS = 900
BATCH = 50  # limite delle API di Wikipedia/Wikidata per richiesta
IATA_LENGTH = 3

#: Pagina Wikipedia per ogni aeroporto di partenza gestito dal portale.
WIKI_PAGES = {
    "VCE": "Venice_Marco_Polo_Airport",
    "TSF": "Treviso_Airport",
    "VRN": "Verona_Villafranca_Airport",
    "BLQ": "Bologna_Guglielmo_Marconi_Airport",
    "BGY": "Milan_Bergamo_Airport",
}

SNAPSHOT = Path(__file__).parent / "data" / "routes.json"

_lock = threading.Lock()
_origin_locks: dict[str, threading.Lock] = {}
_retry_after: dict[str, float] = {}


# ---------------------------------------------------------------------- #
# Cache su disco
# ---------------------------------------------------------------------- #


def _cache_path() -> Path:
    import os

    return Path(os.getenv("FLIGHT_FINDER_CACHE_DIR", ".cache")) / "routes.json"


def _read_cache(origin: str) -> tuple[float, list[str]]:
    try:
        blob = json.loads(_cache_path().read_text())
    except (OSError, ValueError):
        return 0, []
    entry = blob.get(origin, {}) if isinstance(blob, dict) else {}
    if not isinstance(entry, dict):
        return 0, []
    ts, codes = entry.get("ts"), entry.get("destinations")
    if not isinstance(ts, (float, int)) or not isinstance(codes, list):
        return 0, []
    return ts, [c for c in codes if isinstance(c, str) and re.fullmatch("[A-Z]{3}", c)]


def _write_cache(origin: str, destinations: list[str]) -> None:
    path = _cache_path()
    try:
        blob = json.loads(path.read_text()) if path.exists() else {}
    except (OSError, ValueError):
        blob = {}
    if not isinstance(blob, dict):
        blob = {}
    blob[origin] = {"ts": time.time(), "destinations": destinations}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(blob, indent=1))
        tmp.replace(path)
    except OSError as exc:
        logger.warning("Impossibile salvare le rotte di %s: %s", origin, exc)


def _read_snapshot(origin: str) -> list[str]:
    try:
        return json.loads(SNAPSHOT.read_text()).get(origin, [])
    except (OSError, ValueError):
        return []


# ---------------------------------------------------------------------- #
# Estrazione
# ---------------------------------------------------------------------- #


def _client():
    import primp

    return primp.Client(impersonate="chrome", timeout=45)


def _linked_pages(client, wiki_page: str) -> list[str]:
    """Nomi delle pagine collegate nella tabella delle destinazioni."""
    html = client.get(WIKI_HTML.format(page=wiki_page)).text
    start = html.find("Airlines and destinations")
    if start == -1:
        raise RuntimeError(f"Tabella destinazioni non trovata in {wiki_page}")

    section = html[start : start + 150_000]
    pages: list[str] = []
    for row in re.findall(r"<tr>(.*?)</tr>", section, re.S):
        cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)
        if len(cells) < 2:  # riga di intestazione o malformata
            continue
        # La prima cella e' la compagnia, la seconda l'elenco delle destinazioni.
        for href in re.findall(r'<a[^>]*href="\./([^"#]+)"', cells[1]):
            name = html_lib.unescape(urllib.parse.unquote(href)).replace("_", " ")
            if name not in pages:
                pages.append(name)
    return pages


def _resolve_redirects(client, pages: list[str]) -> list[str]:
    """
    Porta ogni titolo alla sua forma canonica.

    Serve davvero: le tabelle linkano "London Heathrow Airport" mentre la pagina
    si chiama "Heathrow Airport", e Wikidata cerca per titolo esatto. Senza
    questo passaggio si perdono Londra, Parigi, Madrid, Roma e New York.
    """
    canonical: dict[str, str] = {}
    for i in range(0, len(pages), BATCH):
        params = urllib.parse.urlencode(
            {
                "action": "query",
                "redirects": "1",
                "format": "json",
                "titles": "|".join(pages[i : i + BATCH]),
            }
        )
        data = json.loads(client.get(f"{WIKI_API}?{params}").text).get("query", {})
        for entry in data.get("redirects", []):
            canonical[entry["from"]] = entry["to"]
    return list(dict.fromkeys(canonical.get(p, p) for p in pages))


def _iata_codes(client, pages: list[str]) -> list[str]:
    """Codici IATA ufficiali da Wikidata (proprieta' P238)."""
    codes: list[str] = []
    for i in range(0, len(pages), BATCH):
        params = urllib.parse.urlencode(
            {
                "action": "wbgetentities",
                "sites": "enwiki",
                "titles": "|".join(pages[i : i + BATCH]),
                "props": "claims",
                "format": "json",
            }
        )
        entities = json.loads(client.get(f"{WIKIDATA_API}?{params}").text).get("entities", {})
        for entity in entities.values():
            claim = entity.get("claims", {}).get("P238")
            if not claim:
                continue
            code = claim[0]["mainsnak"]["datavalue"]["value"]
            if isinstance(code, str) and len(code) == IATA_LENGTH and code not in codes:
                codes.append(code.upper())
    return codes


def _airport_page(client, origin: str) -> str:
    if origin in WIKI_PAGES:
        return WIKI_PAGES[origin]
    if not re.fullmatch("[A-Z]{3}", origin):
        raise ValueError("Codice IATA non valido")
    query = (
        'SELECT DISTINCT ?article WHERE { ?airport wdt:P238 "' + origin + '" . '
        "?article schema:about ?airport; schema:isPartOf <https://en.wikipedia.org/> . "
        "} LIMIT 2"
    )
    params = urllib.parse.urlencode({"query": query, "format": "json"})
    response = client.get(
        "https://query.wikidata.org/sparql?" + params,
        headers={"User-Agent": "FlightFinder/1.0 (airport route lookup, Python primp)"},
        timeout=8,
    )
    rows = json.loads(response.text)["results"]["bindings"]
    if len(rows) != 1:
        raise RuntimeError(f"Pagina aeroporto assente o ambigua per {origin}")
    url = rows[0]["article"]["value"]
    prefix = "https://en.wikipedia.org/wiki/"
    if not url.startswith(prefix):
        raise RuntimeError("Pagina aeroporto non valida")
    return urllib.parse.quote(urllib.parse.unquote(url[len(prefix) :]), safe="")


def fetch(origin: str) -> list[str]:
    """Scarica le destinazioni reali di un aeroporto. Solleva in caso di errore."""
    client = _client()
    page = _airport_page(client, origin.upper())
    pages = _resolve_redirects(client, _linked_pages(client, page))
    codes = [c for c in _iata_codes(client, pages) if c != origin.upper()]
    if not codes:
        raise RuntimeError(f"Nessuna destinazione estratta per {origin}")
    return sorted(codes)


# ---------------------------------------------------------------------- #
# API pubblica
# ---------------------------------------------------------------------- #


def destinations(origin: str, refresh: bool = False) -> list[str]:
    """Aggiorna per origine al primo utilizzo dopo la scadenza."""
    origin = origin.upper()
    with _lock:
        guard = _origin_locks.setdefault(origin, threading.Lock())
    with guard:
        ts, cached = _read_cache(origin)
        known = set(cached).union(_read_snapshot(origin)) - {origin}
        fresh = cached and 0 <= time.time() - ts < CACHE_TTL_SECONDS
        if not refresh and (fresh or time.monotonic() < _retry_after.get(origin, 0)):
            return sorted(known)
        try:
            codes = sorted(known.union(fetch(origin)) - {origin})
        except Exception as exc:
            logger.warning("Aggiornamento rotte %s fallito: %s", origin, exc)
            _retry_after[origin] = time.monotonic() + RETRY_SECONDS
            return sorted(known)
        with _lock:
            _write_cache(origin, codes)
        _retry_after.pop(origin, None)
        return codes


def destinations_for(origins: list[str], known: set[str] | None = None) -> dict[str, list[str]]:
    """
    Elenchi per origine. Il piano flessibile ne verifica l'unione da ogni scalo.
    """
    result = {}
    for origin in origins:
        codes = destinations(origin)
        if known is not None:
            codes = [c for c in codes if c in known]
        result[origin] = codes
    return result
