"""English interface: language choice, names, engine messages and PDF."""

import re
from pathlib import Path

import pytest

from flightcore import airports, i18n


@pytest.fixture
def english():
    token = i18n.set_language("en")
    yield
    i18n.reset(token)


@pytest.fixture
def client():
    from app import app

    return app.test_client()


def test_lingua_da_query_cookie_e_browser(client):
    assert '<html lang="it">' in client.get("/").get_data(as_text=True)
    page = client.get("/", headers={"Accept-Language": "en-US,en;q=0.9"}).get_data(as_text=True)
    assert '<html lang="en">' in page and "Search flights" in page
    # An explicit choice wins over the browser and is remembered in a cookie.
    response = client.get("/?lang=it", headers={"Accept-Language": "en"})
    assert '<html lang="it">' in response.get_data(as_text=True)
    assert "lang=it" in response.headers["Set-Cookie"]
    client.get("/?lang=en")
    assert '<html lang="en">' in client.get("/").get_data(as_text=True)
    assert "Europe, short flights" in client.get("/").get_data(as_text=True)


def test_nessun_testo_italiano_fuori_da_tr_nel_template():
    """Every visible sentence of the page goes through tr(it, en)."""
    template = (Path(__file__).parents[1] / "templates" / "weekends.html").read_text()
    stripped = re.sub(r"\{\{.*?\}\}|\{%.*?%\}", "", template, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", stripped)
    words = set(re.findall(r"[A-Za-zàèéìòù]{4,}", text))
    assert words <= {"Flight", "Finder", "Economy", "Premium", "economy", "Business"}


def test_nomi_inglesi_di_citta_e_aeroporti(english):
    assert airports.details("GDN")["city"] == "Gdańsk"
    assert {airports.details(c)["city"] for c in ("STN", "LTN", "LGW", "LHR")} == {"London"}
    assert {airports.details(c)["city"] for c in ("JFK", "EWR", "LGA")} == {"New York"}
    assert airports.details("VCE") == {
        "code": "VCE",
        "city": "Venice",
        "name": "Venice Marco Polo",
        "country": "it",
    }
    assert airports.details("XXQ")["name"] == "Unidentified airport"
    assert airports.details("VCE", "it")["city"] == "Venezia"
    assert [a["code"] for a in airports.search("venice", 1)] == ["VCE"]
    # Italian names still work as whole words, not as prefixes ("spa" is not Spalato).
    assert airports.search("londra", 1)[0]["city"] == "London"
    assert "SPU" not in [a["code"] for a in airports.search("spa")]


def test_messaggi_del_motore_tradotti():
    assert i18n.translate("Massimo 9 viaggiatori.", "en") == "Nine travelers at most."
    assert i18n.translate("Partenza: scegli da 1 a 10 aeroporti.", "en") == (
        "Departure: choose from 1 to 10 airports."
    )
    assert i18n.translate("Voli diretti · VCE, TSF → BCN · 2026-12-04", "en") == (
        "Direct flights · VCE, TSF → BCN · 2026-12-04"
    )
    assert i18n.translate("Con scalo · Ritorno: BCN → VCE · 2026-12-06", "en") == (
        "With stops · Return: BCN → VCE · 2026-12-06"
    )
    assert i18n.translate(
        "Google vende i voli fino al 20/10/2027: le date successive non sono state cercate.", "en"
    ) == ("Google sells flights up to 20/10/2027: later dates were not searched.")
    # Unknown text and Italian pages are left as they are.
    assert i18n.translate("Massimo 9 viaggiatori.", "it") == "Massimo 9 viaggiatori."
    assert i18n.translate("qualcosa di nuovo", "en") == "qualcosa di nuovo"


def test_errori_api_in_inglese(client):
    response = client.post(
        "/api/search/plan?lang=en", json={"origins": [], "start_date": "x", "end_date": "y"}
    )
    assert response.status_code == 400
    assert response.get_json()["error"] == "Enter the start and end of the search period."
    italian = client.post("/api/search/plan?lang=it", json=[])
    assert italian.get_json()["error"] == "Invia un oggetto JSON."
    assert client.get("/api/search/jobs/nope?lang=en").get_json()["error"] == (
        "Search or result not found."
    )


def test_ogni_frase_del_catalogo_e_usata_nel_codice():
    """A sentence renamed in the engine must not leave a stale translation behind."""
    root = Path(__file__).parents[1]
    sources = "".join(
        path.read_text(encoding="utf-8")
        for path in [*root.glob("flightcore/*.py"), root / "app.py"]
        if path.name != "i18n.py"
    )
    sources = re.sub(r'"\s*\n\s*"', "", sources)  # implicit string concatenation
    missing = [phrase for phrase in i18n.PHRASES if phrase not in sources]
    assert missing == []


def test_pdf_inglese_senza_testi_italiani(english, monkeypatch):
    from flightcore import pdf_export

    texts = []
    monkeypatch.setattr(
        pdf_export.Document,
        "cell",
        lambda self, w=0, h=0, text="", *a, **k: texts.append(str(text)),
    )
    monkeypatch.setattr(
        pdf_export.Document,
        "multi_cell",
        lambda self, w, h, text="", *a, **k: texts.append(str(text)),
    )
    request = {
        "origins": ["VCE"],
        "start_date": "2026-12-04",
        "end_date": "2026-12-06",
        "trip_type": "one_way",
        "adults": 2,
        "children": 0,
        "infants": 0,
    }
    pdf_export.build_pdf(request, [])
    assert "No flights found" in texts
    assert any(t.startswith("From Venice · Fri 4 Dec") and "for 2 travelers" in t for t in texts)
    assert "No flights match these filters." in texts
