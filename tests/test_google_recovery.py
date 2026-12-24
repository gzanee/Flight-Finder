"""Offline regression tests for incomplete pages, overlapping jobs and history."""

import sqlite3
import threading

import pytest

from flightcore.live_quotes import (
    OUTAGE_LIMIT,
    IncompletePage,
    LiveMissingData,
    LiveQuotes,
    LiveTransient,
    ServicePause,
    decode,
)
from tests.test_flexible import (
    GOOGLE_ERROR_PAGE,
    html_payload,
    make_manager,
    request_spec,
    shopping_html,
    wire_row,
)
from tests.test_parallel import SharingLive

SHORT = shopping_html([[None, None, 0, "synthetic"], [[8, None]]])


def test_inline_data_does_not_need_css_class():
    page = (
        html_payload([wire_row()])
        .replace(' class="ds:1"', "")
        .replace("{data:", "{key: 'ds:1', data:")
        .replace(",sideChannel", ", sideChannel")
    )
    quotes, skipped = decode(page, request_spec(), "")
    assert len(quotes) == 1 and not skipped
    with pytest.raises(LiveMissingData):
        decode(page.replace("ds:1", "ds:0"), request_spec(), "")
    with pytest.raises(LiveTransient):
        decode(GOOGLE_ERROR_PAGE.replace(' class="ds:1"', ""), request_spec(), "")


def test_partial_page_never_expands_a_group_or_enters_cache(monkeypatch):
    live = LiveQuotes()
    monkeypatch.setattr(live, "_fetch", lambda _: SHORT)
    with pytest.raises(IncompletePage):
        live.search_many(("VCE", "TSF"), ("NAP", "BCN"), "2027-01-08", request_spec())
    assert live.stats["short_payload"] == 2
    assert not live._cache


def test_repeated_unreadable_pages_pause_without_claiming_http_block(monkeypatch):
    live = LiveQuotes()
    now = [1000.0]
    monkeypatch.setattr("flightcore.live_quotes.time.monotonic", lambda: now[0])
    for _ in range(OUTAGE_LIMIT - 1):
        live._observe_page("missing_script")
    live._observe_page()
    for _ in range(OUTAGE_LIMIT - 1):
        live._observe_page("short_payload")
    with pytest.raises(ServicePause):
        live._observe_page("missing_script")
    with pytest.raises(ServicePause):
        live._fetch(None)
    assert live.stats["outage_stops"] == 1 and live.stats["blocked"] == 0
    now[0] += 121
    live._check_pause()


def test_other_bulk_worker_blocks_launch_without_network(tmp_path, monkeypatch):
    monkeypatch.setenv("FLIGHT_FINDER_CACHE_DIR", str(tmp_path))
    manager, _, jid = make_manager(tmp_path)
    live = LiveQuotes()
    manager.live = live
    monkeypatch.setattr(live, "_fetch", lambda _: pytest.fail("Unexpected network attempt"))
    lease = sqlite3.connect(tmp_path / "google-worker.sqlite3")
    try:
        lease.execute("BEGIN IMMEDIATE")
        manager.run(jid)
        job = manager.get(jid)
        assert job["status"] == "interrupted" and "già usando" in job["issues"][0]
        assert live.stats["http"] == 0
    finally:
        lease.close()


def test_fares_saved_while_history_is_still_waiting(tmp_path, monkeypatch):
    manager, fake, jid = make_manager(tmp_path)
    manager.live = SharingLive(fake)
    history = threading.Event()
    release = threading.Event()
    published = threading.Event()
    save = manager.save

    def slow(*args):
        history.set()
        assert release.wait(5)

    def capture(job):
        save(job)
        if job.get("round_trips") and job["status"] == "running":
            published.set()

    monkeypatch.setattr(fake, "price_insights", slow)
    monkeypatch.setattr(manager, "save", capture)
    worker = threading.Thread(target=manager.run, args=(jid,))
    worker.start()
    try:
        assert history.wait(3) and published.wait(3)
        assert manager.get(jid)["results"]
    finally:
        release.set()
        worker.join(5)
    assert manager.get(jid)["status"] == "complete"
