import json
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import unquote_plus

import pytest

from flightcore import flexible_api, routes
from flightcore.flexible import Schedule, build_plan
from flightcore.routes import destinations as lookup
from tests.test_flexible import request_spec


def test_discover_airport(monkeypatch):
    client = Mock()
    row = {"article": {"value": "https://en.wikipedia.org/wiki/Dublin_Airport"}}
    client.get.return_value = SimpleNamespace(text=json.dumps({"results": {"bindings": [row]}}))
    monkeypatch.setattr(routes, "_client", lambda: client)
    links = Mock(return_value=["Naples"])
    monkeypatch.setattr(routes, "_linked_pages", links)
    monkeypatch.setattr(routes, "_resolve_redirects", lambda _, pages: pages)
    monkeypatch.setattr(routes, "_iata_codes", lambda _, pages: ["NAP", "DUB"])
    assert routes.fetch("dub") == ["NAP"]
    links.assert_called_once_with(client, "Dublin_Airport")
    assert 'wdt:P238 "DUB"' in unquote_plus(client.get.call_args.args[0])
    client.get.return_value.text = json.dumps({"results": {"bindings": [row, row]}})
    with pytest.raises(RuntimeError):
        routes.fetch("DUB")


def test_daily_refresh_and_outage(monkeypatch, tmp_path):
    monkeypatch.setenv("FLIGHT_FINDER_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(routes, "_retry_after", {})
    clock = SimpleNamespace(time=lambda: now, monotonic=lambda: now)
    monkeypatch.setattr(routes, "time", clock)
    fetch = Mock(side_effect=[["NAP"], OSError(), ["BCN"]])
    monkeypatch.setattr(routes, "fetch", fetch)
    monkeypatch.setattr(routes, "_read_snapshot", lambda _: [])
    now = 100000
    assert lookup("DUB") == ["NAP"]
    now += 86399
    assert lookup("DUB") == ["NAP"]
    assert fetch.call_count == 1
    now += 1
    assert lookup("DUB") == ["NAP"]
    assert lookup("DUB") == ["NAP"]
    assert fetch.call_count == 2
    now += 901
    assert lookup("DUB") == ["BCN", "NAP"]
    assert routes._read_cache("DUB") == (now, ["BCN", "NAP"])


def test_partial_catalog_keeps_cross_checks(monkeypatch):
    monkeypatch.setattr(routes, "destinations", lambda origin: ["JFK"] if origin == "DUB" else [])
    spec = request_spec(origins=["DUB", "FCO"], destinations=[], destination_set="real")
    catalog = flexible_api.candidate_routes(spec)
    assert "NAP" in catalog["catalogo_generale"]
    schedule = Schedule(spec, build_plan(spec, catalog)["destinations"])
    assert all((o, d) in schedule.routes for o in spec.origins for d in ("NAP", "JFK"))
