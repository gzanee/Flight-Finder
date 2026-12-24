"""
Handshake di consenso cookie di Google (obbligatorio per gli IP europei).

Perche' serve
-------------
Da un IP UE, ogni richiesta a google.com/travel/flights viene intercettata da
consent.google.com finche' il client non possiede il cookie ``SOCS``. Le
librerie di scraping (fli, fast-flights, swoop) non lo gestiscono: ricevono la
pagina di consenso, non trovano i dati e restituiscono zero risultati senza
sollevare eccezioni. E' la causa del classico "funziona per tutti tranne che a
me" nelle issue di quei progetti.

Questo modulo esegue una volta il flusso "Reject all" (rifiuta tutti i cookie
di profilazione: e' sufficiente a ottenere SOCS ed e' la scelta meno invasiva),
mette in cache il risultato su disco; ``live_quotes`` passa i cookie a ogni
richiesta verso Google Flights.

I cookie salvati valgono finche' Google li accetta: se Google mostra di nuovo
la pagina di consenso a chi li manda, ``renew`` li scarta e rifa' il flusso.
Da dicembre 2026 Google serve anche una pagina di consenso costruita in
JavaScript, senza form HTML: non possiamo rifiutare i cookie da li', quindi lo
diciamo con ``ConsentError`` invece di proseguire senza cookie.
"""

from __future__ import annotations

import html as html_lib
import json
import logging
import os
import re
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

CONSENT_SAVE_URL = "https://consent.google.com/save"
PROBE_URL = "https://www.google.com/travel/flights?hl=en&gl={country}&curr={currency}"

# I cookie SOCS di Google durano ~13 mesi. Prima li rinnovavamo dopo 7 giorni,
# ma un rinnovo puo' fallire (Google cambia la pagina) mentre i cookie vecchi
# funzionano ancora: li teniamo finche' Google li accetta, entro i 13 mesi.
CACHE_TTL_SECONDS = 395 * 24 * 3600

# Segni di una pagina di consenso al posto di Google Flights: il redirect verso
# consent.google.com (vecchio form e nuova pagina JavaScript).
_CONSENT_MARKERS = ("consent.google.com", "ConsentPrimitive")

_RELEVANT_COOKIES = ("SOCS", "CONSENT", "__Secure-ENID")

_lock = threading.Lock()
_cookies: dict[str, str] | None = None
# Cookie per cui l'ultimo rinnovo e' fallito, e quando: chi arriva subito dopo
# con gli stessi cookie si ferma senza rifare il flusso.
_failed: tuple[dict[str, str], float] | None = None
RENEW_RETRY_SECONDS = 60


class ConsentError(RuntimeError):
    """Google chiede il consenso e non riusciamo a rifiutarlo automaticamente."""


def is_consent_page(text: str) -> bool:
    """Vero se Google ha risposto con la pagina di consenso invece dei voli.

    I marcatori stanno nell'intestazione della pagina; una pagina voli valida
    non li contiene nei primi caratteri (verificato sulle pagine reali).
    """
    head = text[:4000]
    return any(marker in head for marker in _CONSENT_MARKERS)


def _cache_path() -> Path:
    return Path(os.getenv("FLIGHT_FINDER_CACHE_DIR", ".cache")) / "google_consent.json"


def _read_cache(any_age: bool = False) -> dict[str, str] | None:
    path = _cache_path()
    try:
        blob = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not any_age and time.time() - blob.get("ts", 0) > CACHE_TTL_SECONDS:
        return None
    cookies = blob.get("cookies")
    # Un cookie di consenso senza SOCS non sblocca nulla: trattalo come assente.
    return cookies if cookies and "SOCS" in cookies else None


def _write_cache(cookies: dict[str, str]) -> None:
    path = _cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"ts": time.time(), "cookies": cookies}))
    except OSError as exc:
        logger.warning("Impossibile scrivere la cache del consenso: %s", exc)


def _hidden_inputs(block: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for match in re.finditer(r'<input[^>]*type="hidden"[^>]*>', block):
        tag = match.group(0)
        name = re.search(r'name="([^"]+)"', tag)
        value = re.search(r'value="([^"]*)"', tag)
        if name:
            fields[name.group(1)] = html_lib.unescape(value.group(1) if value else "")
    return fields


def _perform_handshake(country: str, currency: str) -> dict[str, str]:
    import primp

    client = primp.Client(impersonate="chrome", cookie_store=True, timeout=45)
    headers = {"Accept-Language": "en-US,en;q=0.9"}
    page = client.get(PROBE_URL.format(country=country, currency=currency), headers=headers).text

    if not is_consent_page(page):
        logger.info("Nessun consenso richiesto da questo IP")
        return {}

    # La pagina contiene due form identici per struttura: "Reject all" porta
    # set_eom=true, "Accept all" porta set_eom=false. Isoliamo il primo.
    anchor = page.find('set_eom" value="true"')
    if anchor == -1:
        # La nuova pagina (ConsentPrimitive...) salva la scelta via JavaScript.
        # Non accettiamo mai i cookie al posto dell'utente: ci fermiamo.
        raise ConsentError(
            "Pagina di consenso di Google senza form 'Rifiuta tutto' (nuova versione JavaScript)"
        )
    form = page[page.rfind("<form", 0, anchor) : page.find("</form>", anchor)]

    client.post(
        CONSENT_SAVE_URL,
        data=_hidden_inputs(form),
        headers={**headers, "Content-Type": "application/x-www-form-urlencoded"},
    )

    jar = client.get_cookies("https://www.google.com") or {}
    cookies = {k: v for k, v in jar.items() if k in _RELEVANT_COOKIES}
    if "SOCS" not in cookies:
        raise ConsentError("Handshake completato ma Google non ha rilasciato il cookie SOCS")
    return cookies


def get_cookies(
    country: str = "IT", currency: str = "EUR", refresh: bool = False
) -> dict[str, str]:
    """Restituisce i cookie di consenso, dalla cache o da un nuovo handshake.

    Se l'handshake fallisce restituisce ``{}``: la prima pagina di consenso
    ricevuta passa poi da ``renew``, che ferma la ricerca con un errore chiaro.
    """
    global _cookies
    with _lock:
        if _cookies is not None and not refresh:
            return _cookies
        if not refresh:
            cached = _read_cache()
            if cached:
                _cookies = cached
                return _cookies
        try:
            fresh = _perform_handshake(country, currency)
        except Exception as exc:
            logger.warning("Handshake di consenso fallito (%s)", exc)
            # Senza cookie nuovi teniamo quelli che avevamo (anche scaduti per
            # la nostra cache): li giudichera' Google alla prima richiesta.
            _cookies = _cookies or _read_cache(any_age=True) or {}
            return _cookies
        _cookies = fresh
        if _cookies:
            _write_cache(_cookies)
        return _cookies


def renew(rejected: dict[str, str], country: str = "IT", currency: str = "EUR") -> dict[str, str]:
    """Google ha mostrato la pagina di consenso a chi mandava ``rejected``.

    Se un altro thread li ha gia' rinnovati restituisce i cookie nuovi senza
    rifare il flusso. Altrimenti rifa' l'handshake "Rifiuta tutto"; se non
    riesce solleva ``ConsentError``. I cookie vecchi restano (anche su disco)
    finche' non ne arrivano di nuovi: la nuova pagina di Google non si compila
    da qui, e un rifiuto passeggero non deve lasciarci senza cookie.
    """
    global _cookies, _failed
    with _lock:
        if _cookies is not None and _cookies != rejected:
            return _cookies
        recent = _failed and time.monotonic() - _failed[1] < RENEW_RETRY_SECONDS
        if recent and _failed[0] == rejected:
            raise ConsentError("rinnovo appena fallito")
        try:
            fresh = _perform_handshake(country, currency)
            if not fresh:
                # Google dice che non serve consenso, ma ci ha appena mostrato
                # la pagina: non insistiamo.
                raise ConsentError("Google chiede il consenso anche se il flusso dice di no")
        except Exception as exc:
            _failed = (dict(rejected), time.monotonic())
            raise ConsentError(str(exc)) from exc
        _failed = None
        _cookies = fresh
        _write_cache(_cookies)
        return _cookies
