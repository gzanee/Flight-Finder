"""Offline restarts, incremental search, failure isolation and rechecks."""

import sqlite3
from dataclasses import replace

import pytest

from flightcore.flexible_jobs import JobManager
from flightcore.live_quotes import LiveMissingData, LiveQuotes
from tests.test_flexible import html_payload, query_airports, request_spec, row_for


@pytest.fixture
def restart(tmp_path, monkeypatch):
    calls = []

    def fetch(query):
        origins, destinations, day = query_airports(query)
        calls.append((origins, destinations, day))
        return html_payload([row_for(o, d, day) for o in origins for d in destinations])

    def make():
        live = JobManager(tmp_path / "jobs.db").live
        monkeypatch.setattr(live, "_fetch", fetch)
        return live

    return make, calls


DAY = "2026-10-02"


def test_reuse_after_restart_and_only_fetch_new_routes(restart):
    make, calls = restart
    r = request_spec()
    original = make().search("VCE", "NAP", DAY, r)
    assert original["quotes"]
    live = make()
    result = live.search_many(("VCE",), ("NAP", "MAD"), DAY, replace(r, budget=120))
    assert result["VCE", "NAP"] == original
    assert live.stats["disk_hits"] == 1
    assert calls == [(("VCE",), ("NAP",), DAY), (("VCE",), ("MAD",), DAY)]
    make().search("VCE", "NAP", DAY, r, fresh=True)
    assert len(calls) == 3


def test_filters_expiry_and_bad_data(restart):
    make, calls = restart
    live = make()
    r = request_spec()
    live.search("VCE", "NAP", DAY, r)
    make().search("VCE", "NAP", DAY, replace(r, adults=2))
    make().search("VCE", "NAP", DAY, replace(r, departure_min="17:00"))
    assert len(calls) == 3
    with sqlite3.connect(live._store.path) as db:
        db.execute("UPDATE legs_v1 SET saved=saved-301")
    make().search("VCE", "NAP", DAY, r)
    with sqlite3.connect(live._store.path) as db:
        db.execute("UPDATE legs_v1 SET body='invalid'")
    make().search("VCE", "NAP", DAY, r)
    assert len(calls) == 5


def test_partial_or_failed_response_is_not_a_cached_empty(restart, monkeypatch):
    make, calls = restart
    r = request_spec()
    live = make()

    def fail(*args):
        raise LiveMissingData("bad page")

    monkeypatch.setattr(live, "_request_group", fail)
    with pytest.raises(LiveMissingData):
        live.search("VCE", "NAP", DAY, r)
    monkeypatch.setattr(
        live,
        "_request_group",
        lambda *a: {
            ("VCE", "NAP"): {"quotes": [], "unverified": 1, "empty": False},
            ("VCE", "MAD"): {"quotes": [], "unverified": 0, "empty": True},
        },
    )
    live.search_many(("VCE",), ("NAP", "MAD"), DAY, r)
    assert not live._cache
    assert make().search("VCE", "MAD", DAY, r)["quotes"]
    assert len(calls) == 1


def test_clear_prices_clears_persistent_cache(restart, monkeypatch):
    import app

    make, calls = restart
    live = make()
    live.search("VCE", "NAP", DAY, request_spec())
    monkeypatch.setattr(app.flexible_api.manager, "live", live)
    assert app.app.test_client().delete("/api/cache").get_json()["success"]
    make().search("VCE", "NAP", DAY, request_spec())
    assert len(calls) == 2


def test_round_trip_distinguishes_return_windows(monkeypatch):
    live = LiveQuotes()
    monkeypatch.setattr(live, "_round_trip", lambda *args: {"time": args[-1].return_min})
    r = request_spec()
    for hour in ("08:00", "16:00"):
        assert (
            live.round_trip("VCE", "NAP", DAY, "2026-10-04", replace(r, return_min=hour))["time"]
            == hour
        )


def test_overlapping_weekends_only_request_new_day(restart):
    make, calls = restart
    r = request_spec()
    days = ["2027-01-08", "2027-01-15", "2027-01-22", "2027-01-29"]
    initial = make()
    for day in days[:-1]:
        initial.search("VCE", "NAP", day, r)
    calls.clear()
    extended = make()
    for day in days:
        assert extended.search("VCE", "NAP", day, r)["quotes"]
    assert calls == [(("VCE",), ("NAP",), days[-1])]
    assert extended.stats["disk_hits"] == len(days) - 1


def test_cache_write_failure_keeps_live_result(tmp_path, monkeypatch):
    path = tmp_path / "not-a-database"
    path.mkdir()
    live = LiveQuotes(cache_path=path)
    monkeypatch.setattr(live, "_fetch", lambda q: html_payload([row_for("VCE", "NAP", DAY)]))
    assert live.search("VCE", "NAP", DAY, request_spec())["quotes"]


def test_known_empty_reused_after_restart(restart, monkeypatch):
    make, calls = restart
    live = make()
    empty = {"quotes": [], "unverified": 0, "empty": True}
    monkeypatch.setattr(live, "_request_group", lambda *a: {("VCE", "NAP"): empty})
    live.search("VCE", "NAP", DAY, request_spec())
    assert make().search("VCE", "NAP", DAY, request_spec()) == empty
    assert not calls
