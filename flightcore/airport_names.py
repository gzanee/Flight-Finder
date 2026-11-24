"""
Nomi di aeroporti e citta' in italiano e in inglese, da Wikidata.

``airportsdata`` e ``fli`` danno nomi inglesi o locali, non sempre coerenti:
"Gdańsk Lech Wałęsa Airport" invece di Danzica, "Kos Island" o "Newark" come
citta'. Wikidata ha l'etichetta dell'aeroporto e della citta' servita (P931)
in ogni lingua. Gli snapshot in ``data/airport_names_<lingua>.json`` coprono
gli aeroporti del portale; gli altri restano col nome del catalogo offline.

Rigenera con ``python -m flightcore.airport_names`` (tutte le lingue) oppure
``python -m flightcore.airport_names en``.
"""

from __future__ import annotations

import json
import re
import sys
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

from . import airports

SPARQL = "https://query.wikidata.org/sparql"
USER_AGENT = "flight-finder/1.0 (personal project)"
DATA = Path(__file__).with_name("data")
BATCH = 150
LANGUAGES = ("it", "en")
# P931 sometimes names a region or the wrong entity (LMP: a dog breed), and
# archaic exonyms (Coo, Candia, Ragusa for Dubrovnik) are hard to recognize.
# Secondary airports sold under a metro name are grouped with that city.
CITY_OVERRIDES = {
    "it": {
        "AAL": "Aalborg",
        "ACE": "Lanzarote",
        "AYT": "Antalya",
        "BSL": "Basilea",
        "BVA": "Parigi",
        "BWK": "Brač",
        "CHQ": "Chania",
        "CRL": "Bruxelles",
        "DBV": "Dubrovnik",
        "DFW": "Dallas",
        "DUS": "Düsseldorf",
        "EMA": "East Midlands",
        "EVE": "Narvik",
        "EWR": "New York",
        "HER": "Heraklion",
        "ICN": "Seul",
        "JSI": "Skiathos",
        "KGS": "Kos",
        "LMP": "Lampedusa",
        "LPA": "Gran Canaria",
        "MAH": "Minorca",
        "NCL": "Newcastle",
        "NOC": "Knock",
        "NRN": "Düsseldorf Weeze",
        "OSL": "Oslo",
        "POZ": "Poznań",
        "PVK": "Preveza",
        "RMU": "Murcia",
        "SID": "Sal",
        "TSR": "Timișoara",
    },
    "en": {
        "AAL": "Aalborg",
        "ACE": "Lanzarote",
        "AOK": "Karpathos",
        "AYT": "Antalya",
        "BSL": "Basel",
        "BVA": "Paris",
        "BWK": "Brač",
        "CHQ": "Chania",
        "CRL": "Brussels",
        "DBV": "Dubrovnik",
        "DFW": "Dallas",
        "DUS": "Düsseldorf",
        "EMA": "East Midlands",
        "EVE": "Narvik",
        "EWR": "New York",
        "HER": "Heraklion",
        "IAD": "Washington",
        "ICN": "Seoul",
        "JFK": "New York",
        "JSI": "Skiathos",
        "KGS": "Kos",
        "LGA": "New York",
        "LMP": "Lampedusa",
        "LPA": "Gran Canaria",
        "MAH": "Menorca",
        "NCL": "Newcastle",
        "NOC": "Knock",
        "NRN": "Düsseldorf Weeze",
        "OSL": "Oslo",
        "PMI": "Palma de Mallorca",
        "POZ": "Poznań",
        "PVK": "Preveza",
        "RMU": "Murcia",
        "SID": "Sal",
        "TLV": "Tel Aviv",
        "TOS": "Tromsø",
        "TSR": "Timișoara",
        "VIT": "Vitoria",
        "ZNZ": "Zanzibar",
    },
}
QUERY = """SELECT ?iata ?airportLabel ?cityLabel WHERE {
 VALUES ?iata { %s }
 ?airport wdt:P238 ?iata .
 OPTIONAL { ?airport wdt:P931 ?city . }
 SERVICE wikibase:label { bd:serviceParam wikibase:language "%s". }
}"""


def path(language: str) -> Path:
    return DATA / f"airport_names_{language}.json"


def portal_codes() -> set[str]:
    """Origini, destinazioni delle rotte, rose curate e alias."""
    routes = json.loads((DATA / "routes.json").read_text(encoding="utf-8"))
    codes = set(airports.HOME_AIRPORTS)
    for origin, destinations in routes.items():
        if origin != "_meta":
            codes.update([origin, *destinations])
    for _, listed in airports.DESTINATION_SETS.values():
        codes.update(listed)
    for listed in airports.CITY_ALIASES.values():
        codes.update(listed)
    return codes


def _label(value: str | None) -> str | None:
    # Without a label in the language Wikidata returns the bare entity id.
    if not value or re.fullmatch(r"Q\d+", value):
        return None
    return value[0].upper() + value[1:]


def pick_city(airport_name: str | None, cities: list[str]) -> str | None:
    """P931 can list several places (GDN: Danzica, Tripla Citta'): prefer the named one."""
    if not cities:
        return None
    named = [c for c in cities if airport_name and c.lower() in airport_name.lower()]
    # "Palma di Maiorca" over "Maiorca"; otherwise a stable alphabetical choice.
    return max(named, key=len) if named else sorted(cities)[0]


def fetch(codes: set[str], language: str = "it") -> dict[str, dict[str, str]]:
    found: dict[str, tuple[str | None, list[str]]] = {}
    ordered = sorted(codes)
    for start in range(0, len(ordered), BATCH):
        values = " ".join(f'"{code}"' for code in ordered[start : start + BATCH])
        query = QUERY % (values, language)
        url = SPARQL + "?format=json&query=" + urllib.parse.quote(query)
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=90) as response:
            rows = json.load(response)["results"]["bindings"]
        for row in rows:
            code = row["iata"]["value"]
            name, cities = found.setdefault(code, (None, []))
            name = name or _label(row.get("airportLabel", {}).get("value"))
            city = _label(row.get("cityLabel", {}).get("value"))
            if city and city not in cities:
                cities.append(city)
            found[code] = (name, cities)
    overrides = CITY_OVERRIDES[language]
    names = {}
    for code, (label, cities) in sorted(found.items()):
        name = re.sub(r"\s*\([A-Z]{3}\)$", "", label) if label else None
        entry = {"name": name, "city": overrides.get(code) or pick_city(name, cities)}
        entry = {k: v for k, v in entry.items() if v}
        if entry:
            names[code] = entry
    return names


def main(languages=LANGUAGES):
    codes = portal_codes()
    for language in languages:
        names = fetch(codes, language)
        payload = {
            "_meta": {"generato": date.today().isoformat(), "fonte": "Wikidata (P238, P931)"},
            "airports": names,
        }
        target = path(language)
        target.write_text(
            json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
        print(f"{len(names)} aeroporti in {target}")


if __name__ == "__main__":
    main(sys.argv[1:] or LANGUAGES)
