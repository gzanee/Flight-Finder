"""Parallel Google requests: same results as the serial search, within the limits."""

import threading
import time
from itertools import pairwise
from types import SimpleNamespace

import pytest

from flightcore.flexible_jobs import Ahead
from flightcore.live_quotes import (
    LiveBlocked,
    LiveMissingData,
    LiveQuotes,
    LiveTransient,
    concurrency,
    max_rate,
    seconds_per_search,
)
from tests.test_flexible import (
    GOOGLE_ERROR_PAGE,
    make_manager,
    null_results_payload,
    request_spec,
    shopping_html,
)


def test_ahead_hands_results_back_in_order_whatever_finishes_first():
    def fetch(n):
        time.sleep((5 - n) * 0.01)  # the last item finishes first
        return n * 10

    with Ahead(range(5), fetch, 4) as ahead:
        assert [(item, get()) for item, get in ahead] == [(n, n * 10) for n in range(5)]


def test_one_worker_fetches_each_item_only_when_its_turn_comes():
    fetched = []
    with Ahead(range(3), lambda n: fetched.append(n) or n, 1) as ahead:
        for item, get in ahead:
            assert fetched == list(range(item))  # nothing fetched ahead
            get()
            if item == 1:
                break
    assert fetched == [0, 1]


def test_leaving_early_cancels_what_has_not_started_and_waits_for_the_rest():
    started, finished = [], []
    gate = threading.Event()

    def fetch(n):
        started.append(n)
        gate.wait(1)
        time.sleep(0.05)
        finished.append(n)
        return n

    with Ahead(range(20), fetch, 2) as ahead:
        for _item, get in ahead:
            gate.set()
            get()
            break  # stopped by the user after the first result
    assert set(finished) == set(started)  # no request left running
    assert len(started) < 20


def run_job(tmp_path, workers, **spec):
    r = request_spec(end_date="2026-10-31", destinations=["BCN", "MAD", "LIS"], **spec)
    m, live, jid = make_manager(tmp_path, r)
    live.concurrency = workers
    m.run(jid)
    return m.get(jid), live


@pytest.mark.parametrize("spec", [{}, {"max_stops": 1}, {"trip_type": "one_way"}])
def test_parallel_search_finds_the_same_trips_with_the_same_requests(tmp_path, spec):
    serial, serial_live = run_job(tmp_path / "serial", 1, **spec)
    parallel, parallel_live = run_job(tmp_path / "parallel", 4, **spec)
    assert parallel["status"] == serial["status"] == "complete"
    assert parallel["results"].keys() == serial["results"].keys() and serial["results"]
    assert sorted(parallel_live.calls) == sorted(serial_live.calls)
    assert sorted(parallel_live.insight_calls) == sorted(serial_live.insight_calls)
    assert sorted(parallel_live.round_trip_calls) == sorted(serial_live.round_trip_calls)
    assert parallel["completed"] == parallel["total"] == serial["total"]


def test_stopping_a_parallel_search_keeps_a_cursor_that_resumes_to_the_same_trips(tmp_path):
    expected, _ = run_job(tmp_path / "serial", 1)
    r = request_spec(end_date="2026-10-31", destinations=["BCN", "MAD", "LIS"])
    m, live, jid = make_manager(tmp_path / "stopped", r)
    live.concurrency = 4
    original, seen = live.search_many, []

    def search_many(*args, **kwargs):
        seen.append(args)
        if len(seen) == 5:
            m.cancel(jid)  # the user presses Stop while requests are in flight
        return original(*args, **kwargs)

    live.search_many = search_many
    m.run(jid)
    stopped = m.get(jid)
    assert stopped["status"] == "cancelled" and stopped["completed"] < stopped["total"]
    m.resume(jid)
    live.search_many = original
    m.run(jid)
    resumed = m.get(jid)
    assert resumed["status"] == "complete"
    assert resumed["results"].keys() == expected["results"].keys()


def test_a_block_in_one_parallel_request_stops_the_search(tmp_path):
    r = request_spec(end_date="2026-10-31", destinations=["BCN", "MAD", "LIS"])
    m, live, jid = make_manager(tmp_path, r)
    live.concurrency = 4
    original = live.search_many

    def search_many(*args, **kwargs):
        if args[2] == "2026-10-09":
            live.block = True
        return original(*args, **kwargs)

    live.search_many = search_many
    m.run(jid)
    job = m.public(jid)
    assert job["status"] == "blocked" and job["issues"] == ["Google limitato"]


# Requests Google keeps failing


def without_times(value):
    """Trips as found, without when each price was read."""
    if isinstance(value, dict):
        return {k: without_times(v) for k, v in value.items() if k != "checked_at"}
    return value


def failing_first(times, error=LiveTransient):
    """fetch(n) = n * 10, but item 1 fails `times` times (Google's error or no data)."""
    tries = []

    def fetch(n):
        tries.append(n)
        if n == 1 and tries.count(1) <= times:
            raise error("Google non ha risposto")
        return n * 10

    return fetch, tries


@pytest.mark.parametrize("error", [LiveTransient, LiveMissingData])
@pytest.mark.parametrize("workers", [1, 3])
def test_a_request_google_kept_failing_is_asked_again_later_in_order(monkeypatch, workers, error):
    monkeypatch.setattr("flightcore.flexible_jobs.DEFERRED_PAUSES", (0.05, 0.05))
    fetch, tries = failing_first(2, error)
    with Ahead(range(4), fetch, workers) as ahead:
        assert [(item, get()) for item, get in ahead] == [(n, n * 10) for n in range(4)]
    assert tries.count(1) == 3  # the first turn and both later ones
    if workers > 1:
        assert tries.index(3) < len(tries) - 1 - tries[::-1].index(1)  # the rest went on


@pytest.mark.parametrize("error", [LiveTransient, LiveMissingData])
def test_a_request_that_keeps_failing_still_stops_the_search(monkeypatch, error):
    monkeypatch.setattr("flightcore.flexible_jobs.DEFERRED_PAUSES", (0, 0))
    fetch, tries = failing_first(99, error)
    with Ahead(range(3), fetch, 2) as ahead, pytest.raises(error):
        for _item, get in ahead:
            get()
    assert tries.count(1) == 3


def test_stop_during_the_pause_asks_no_more(monkeypatch):
    monkeypatch.setattr("flightcore.flexible_jobs.DEFERRED_PAUSES", (30, 60))
    fetch, tries = failing_first(99)
    started = time.monotonic()
    with Ahead(range(2), fetch, 1, running=lambda: False) as ahead, pytest.raises(LiveTransient):
        for _item, get in ahead:
            get()
    assert tries == [0, 1] and time.monotonic() - started < 1


def test_the_pause_never_sleeps_a_negative_time(monkeypatch):
    """The clock can pass the deadline between the check and the sleep."""
    monkeypatch.setattr("flightcore.flexible_jobs.DEFERRED_PAUSES", (0.5,))
    clock, slept = [0.0], []

    def monotonic():
        clock[0] += 0.3  # every reading is later
        return clock[0]

    def sleep(seconds):
        if seconds < 0:
            raise ValueError("sleep length must be non-negative")
        slept.append(seconds)

    monkeypatch.setattr("flightcore.flexible_jobs.time.monotonic", monotonic)
    monkeypatch.setattr("flightcore.flexible_jobs.time.sleep", sleep)
    fetch, _tries = failing_first(1)
    with Ahead(range(2), fetch, 1) as ahead:
        assert [get() for _item, get in ahead] == [0, 10]
    assert all(seconds >= 0 for seconds in slept)


def test_other_errors_are_not_asked_again():
    tries = []

    def fetch(n):
        tries.append(n)
        raise LiveBlocked("Google limitato")

    with Ahead(range(1), fetch, 1) as ahead, pytest.raises(LiveBlocked):
        for _item, get in ahead:
            get()
    assert tries == [0]


def test_a_page_without_data_keeps_its_two_tries_per_turn(tmp_path, monkeypatch):
    """Deferred turns repeat the same attempts: 2 per turn, 3 turns, then the stop."""
    monkeypatch.setattr("flightcore.flexible_jobs.DEFERRED_PAUSES", (0, 0))
    monkeypatch.setattr("flightcore.live_quotes.time.sleep", lambda _seconds: None)
    live, asked = LiveQuotes(), []

    def fetch(query):
        asked.append(query)
        return "<html>home page</html>"

    monkeypatch.setattr(live, "_fetch", fetch)
    r = request_spec()
    with (
        Ahead(range(1), lambda _n: live.search("VCE", "BCN", "2026-10-02", r), 1) as ahead,
        pytest.raises(LiveMissingData),
    ):
        for _item, get in ahead:
            get()
    assert len(asked) == 6 and live.stats["unreadable"] == 6


def test_google_failing_nearly_everything_pauses_every_request(monkeypatch):
    live = LiveQuotes()
    clock = [1000.0]
    monkeypatch.setattr("flightcore.live_quotes.time.monotonic", lambda: clock[0])
    for _ in range(7):
        live._outcome(True)
    for n in range(13):
        live._outcome(False, f"page {n}")
    assert live.stats["global_pauses"] == 0  # 13 of 20 failed: requests go on
    live._outcome(False, "page 13")  # 14 of the last 20 first requests
    assert live.stats["global_pauses"] == 1 and live._next_start == 1030.0
    live._outcome(False)
    assert live.stats["global_pauses"] == 1  # the count starts again after a pause


def test_retries_of_stubborn_pages_are_not_a_broad_failure():
    live = LiveQuotes()
    for n in range(40):
        live._outcome(n % 2 == 0, f"page {n}")  # first requests: half fail
    for _ in range(10):
        for page in ("page 1", "page 3", "page 5"):
            live._outcome(False, page)  # their retries keep failing
    assert live.stats["global_pauses"] == 0
    live._outcome(True, "page 1")  # answered: a later failure counts again
    for n in range(14):
        live._outcome(False, f"new {n}")
    assert live.stats["global_pauses"] == 1


def test_a_page_fetched_ahead_gets_one_attempt_and_its_turn_asks_again(monkeypatch):
    monkeypatch.setattr("flightcore.live_quotes.time.sleep", lambda _seconds: None)
    live, asked = LiveQuotes(), []
    pages = ["<html>home page</html>", GOOGLE_ERROR_PAGE]

    def fetch(query):
        asked.append(query)
        return pages.pop(0) if pages else shopping_html(null_results_payload("VCE", "BCN"))

    monkeypatch.setattr(live, "_fetch", fetch)
    r = request_spec()
    live.prefetch_many(("VCE",), ("BCN",), "2026-10-02", r)
    assert len(asked) == 1  # no retry ahead of time
    live.prefetch_many(("VCE",), ("BCN",), "2026-10-02", r)
    assert len(asked) == 2  # Google's error: no backoff either
    assert live.search("VCE", "BCN", "2026-10-02", r)["empty"]
    assert len(asked) == 3


@pytest.mark.parametrize("error", [LiveTransient, LiveMissingData])
def test_a_search_with_a_stubborn_request_completes_with_the_same_trips(
    tmp_path, monkeypatch, error
):
    monkeypatch.setattr("flightcore.flexible_jobs.DEFERRED_PAUSES", (0, 0))
    expected, expected_live = run_job(tmp_path / "serial", 1)
    r = request_spec(end_date="2026-10-31", destinations=["BCN", "MAD", "LIS"])
    m, live, jid = make_manager(tmp_path / "stubborn", r)
    live.concurrency = 3
    original, failed = live.search_many, []

    def search_many(*args, **kwargs):
        if args[2] == "2026-10-09" and len(failed) < 2:
            failed.append(args)
            raise error("Google non ha risposto")
        return original(*args, **kwargs)

    live.search_many = search_many
    m.run(jid)
    job = m.get(jid)
    assert job["status"] == "complete" and len(failed) == 2
    assert without_times(job["results"]) == without_times(expected["results"])
    assert sorted(live.calls) == sorted(expected_live.calls)


# The network layer


def fake_google(monkeypatch, status=200, delay=0.02):
    import primp

    state = {"in_flight": 0, "peak": 0, "starts": [], "clients": 0}
    lock = threading.Lock()

    def client(**kwargs):
        state["clients"] += 1

        def get(*args, **kw):
            with lock:
                state["in_flight"] += 1
                state["peak"] = max(state["peak"], state["in_flight"])
                state["starts"].append(time.monotonic())
            time.sleep(delay)
            with lock:
                state["in_flight"] -= 1
            return SimpleNamespace(status_code=status, text=shopping_html(null_results_payload()))

        return SimpleNamespace(get=get)

    monkeypatch.setattr(primp, "Client", client)
    return state


def search_days(live, days):
    threads = [
        threading.Thread(
            target=lambda d=d: live.search("VCE", "ADB", f"2026-10-{d:02d}", request_spec())
        )
        for d in days
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def test_requests_in_flight_never_exceed_the_concurrency(monkeypatch):
    monkeypatch.setenv("FLIGHT_FINDER_GOOGLE_CONCURRENCY", "3")
    monkeypatch.setenv("FLIGHT_FINDER_GOOGLE_INTERVAL", "0.3")
    monkeypatch.setenv("FLIGHT_FINDER_GOOGLE_MAX_RATE", "10")
    state = fake_google(monkeypatch, delay=0.4)  # longer than the 0.1 s between starts
    live = LiveQuotes()
    live.request_interval = 0.0  # the test measures overlap, not the pause
    search_days(live, range(1, 13))
    assert state["peak"] == 3 and len(state["starts"]) == 12
    assert state["clients"] == 3  # one kept-alive connection per slot


def test_starts_are_spaced_by_the_rate_cap(monkeypatch):
    monkeypatch.setenv("FLIGHT_FINDER_GOOGLE_CONCURRENCY", "6")
    monkeypatch.setenv("FLIGHT_FINDER_GOOGLE_MAX_RATE", "20")
    state = fake_google(monkeypatch, delay=0.0)
    live = LiveQuotes()
    live.request_interval = 0.0
    search_days(live, range(1, 11))
    starts = sorted(state["starts"])
    gaps = [b - a for a, b in pairwise(starts)]
    assert min(gaps) >= 0.045  # 1/20 s, minus timer noise


def test_each_slot_still_pauses_after_its_own_response(monkeypatch):
    monkeypatch.setenv("FLIGHT_FINDER_GOOGLE_CONCURRENCY", "1")
    monkeypatch.setenv("FLIGHT_FINDER_GOOGLE_INTERVAL", "0.3")
    state = fake_google(monkeypatch, delay=0.0)
    live = LiveQuotes()
    search_days(live, [1])
    live.search("VCE", "ADB", "2026-10-02", request_spec())
    assert state["starts"][1] - state["starts"][0] >= 0.29


def test_a_block_stops_every_slot_without_another_request(monkeypatch):
    monkeypatch.setenv("FLIGHT_FINDER_GOOGLE_CONCURRENCY", "4")
    state = fake_google(monkeypatch, status=429, delay=0.0)
    live = LiveQuotes()
    with pytest.raises(LiveBlocked):
        live.search("VCE", "ADB", "2026-10-01", request_spec())
    for day in range(2, 6):
        with pytest.raises(LiveBlocked):
            live.search("VCE", "ADB", f"2026-10-{day:02d}", request_spec())
    assert len(state["starts"]) == 1


def test_parallel_settings_have_safe_bounds(monkeypatch):
    assert concurrency() == 2  # the default measured as sustainable
    for value, expected in (("0", 1), ("2", 2), ("99", 3), ("x", concurrency())):
        monkeypatch.setenv("FLIGHT_FINDER_GOOGLE_CONCURRENCY", value)
        assert concurrency() == expected
    for value, expected in (("0", 0.1), ("3", 3.0), ("1e9", 10.0), ("nan", max_rate())):
        monkeypatch.setenv("FLIGHT_FINDER_GOOGLE_MAX_RATE", value)
        assert max_rate() == expected
    monkeypatch.setenv("FLIGHT_FINDER_GOOGLE_CONCURRENCY", "1")
    serial = seconds_per_search(request_spec())
    monkeypatch.setenv("FLIGHT_FINDER_GOOGLE_CONCURRENCY", "2")
    assert seconds_per_search(request_spec()) == pytest.approx(serial / 2, rel=0.1)


def test_a_page_without_data_pauses_every_slot(monkeypatch):
    monkeypatch.setenv("FLIGHT_FINDER_GOOGLE_CONCURRENCY", "2")
    live = LiveQuotes()
    live._pause_all(5)
    assert live._next_start >= time.monotonic() + 4.9
    live._pause_all(1)  # a shorter pause never shortens the one in force
    assert live._next_start >= time.monotonic() + 4.8


# Adaptive rate, shared requests, pages fetched ahead


def test_rate_halves_when_google_fails_and_climbs_back_when_it_answers(monkeypatch):
    monkeypatch.setenv("FLIGHT_FINDER_GOOGLE_MAX_RATE", "4")
    live = LiveQuotes()
    clock = [1000.0]
    monkeypatch.setattr("flightcore.live_quotes.time.monotonic", lambda: clock[0])
    for _ in range(13):
        live._outcome(True)
    for _ in range(7):
        live._outcome(False)
    assert live.rate == 4.0  # 7 of the last 20 failed: not yet
    live._outcome(False)  # 8 of the last 20
    assert live.rate == 2.0 and live.stats["slow_downs"] == 1
    live._outcome(False)
    assert live.rate == 2.0  # at most one slow-down every 5 s
    clock[0] += 5
    live._outcome(False)
    assert live.rate == 1.0 and live.start_spacing == 1.0
    clock[0] += 5
    live._outcome(False)
    assert live.rate == 1.0  # never below the serial pace
    for _ in range(16):
        clock[0] += 2
        live._outcome(True)
    assert live.rate == 1.0  # still 4 failures in the last 20
    clock[0] += 2
    live._outcome(True)  # 3 of the last 20
    assert live.rate == 1.25
    for _ in range(40):
        clock[0] += 2
        live._outcome(True)
    assert live.rate == 4.0  # back to the cap, never above it
    assert live.stats["lowest_rate"] == 1.0


def test_a_cap_below_the_floor_is_kept(monkeypatch):
    monkeypatch.setenv("FLIGHT_FINDER_GOOGLE_MAX_RATE", "0.5")
    live = LiveQuotes()
    for _ in range(20):
        live._outcome(False)
    assert live.rate == 0.5


def test_identical_requests_in_flight_are_sent_once(monkeypatch):
    live = LiveQuotes()
    sent, gate = [], threading.Event()

    def request(origins, destinations, day, r, inbound):
        sent.append((origins, destinations, day))
        gate.wait(1)
        return {(origins[0], destinations[0]): {"quotes": [], "unverified": 0, "empty": True}}

    monkeypatch.setattr(live, "_request_group", request)
    answers = []
    threads = [
        threading.Thread(
            target=lambda: answers.append(live.search("VCE", "BCN", "2026-10-02", request_spec()))
        )
        for _ in range(3)
    ]
    for t in threads:
        t.start()
    time.sleep(0.1)
    gate.set()
    for t in threads:
        t.join()
    assert len(sent) == 1 and len(answers) == 3 and live.stats["shared"] == 2


def test_a_page_fetched_ahead_is_used_later_without_asking_again(monkeypatch):
    live = LiveQuotes()
    sent = []

    def request(origins, destinations, day, r, inbound):
        sent.append(day)
        return {(origins[0], destinations[0]): {"quotes": [], "unverified": 0, "empty": True}}

    monkeypatch.setattr(live, "_request_group", request)
    r = request_spec()
    live.prefetch_many(("VCE",), ("BCN",), "2026-10-09", r)
    clock = time.monotonic()
    monkeypatch.setattr("flightcore.live_quotes.time.monotonic", lambda: clock + 600)
    live.search("VCE", "BCN", "2026-10-09", r)  # 10 minutes later: still the fetched page
    assert sent == ["2026-10-09"]
    monkeypatch.setattr("flightcore.live_quotes.time.monotonic", lambda: clock + 1000)
    live.search("VCE", "BCN", "2026-10-09", r)  # older than 15 minutes: asked again
    assert sent == ["2026-10-09", "2026-10-09"]


class SharingLive:
    """FakeLive with a cache and one request per identical page, like LiveQuotes."""

    shares_results = True

    def __init__(self, live):
        self.live, self.concurrency = live, 2
        self.lock, self.pages, self.fetched = threading.Lock(), {}, []

    def __getattr__(self, name):
        return getattr(self.live, name)

    def _page(self, key, fetch):
        with self.lock:
            if key not in self.pages:
                self.pages[key] = fetch()
                self.fetched.append(key)
            return self.pages[key]

    def search_many(self, origins, destinations, day, request, inbound=False, fresh=False):
        key = ("search", tuple(origins), tuple(destinations), day, inbound)
        return self._page(
            key, lambda: self.live.search_many(origins, destinations, day, request, inbound)
        )

    def prefetch_many(self, origins, destinations, day, request, inbound=False):
        self.search_many(origins, destinations, day, request, inbound)

    def round_trip(self, *args):
        return self._page(("rt", *args[:4]), lambda: self.live.round_trip(*args))

    def prefetch_round_trip(self, *args):
        self.round_trip(*args)


def test_fetching_ahead_finds_the_same_trips_with_no_page_asked_twice(tmp_path):
    serial, serial_live = run_job(tmp_path / "serial", 1)
    r = request_spec(end_date="2026-10-31", destinations=["BCN", "MAD", "LIS"])
    m, fake, jid = make_manager(tmp_path / "ahead", r)
    live = SharingLive(fake)
    m.live = live
    m.run(jid)
    job = m.get(jid)
    assert job["status"] == "complete"
    assert job["results"].keys() == serial["results"].keys()
    assert len(live.fetched) == len(set(live.fetched))
    assert sorted(fake.calls) == sorted(serial_live.calls)  # each page asked once
    assert sorted(fake.round_trip_calls) == sorted(serial_live.round_trip_calls)


@pytest.mark.parametrize("inbound", [False, True])
def test_resume_keeps_successes_after_a_gap(tmp_path, monkeypatch, inbound):
    monkeypatch.setattr("flightcore.flexible_jobs.DEFERRED_PAUSES", (0, 0))
    spec = request_spec(destinations=["BCN", "MAD", "LIS"], max_stops=1)
    ref, _, ref_id = make_manager(tmp_path / "reference", spec)
    ref.run(ref_id)
    manager, live, jid = make_manager(tmp_path / "gap", spec)
    live.concurrency = 2
    original = live.search_many

    def broken(origins, destinations, day, request, **kwargs):
        if kwargs.get("inbound", False) == inbound and "BCN" in (*origins, *destinations):
            raise LiveMissingData("No shopping rows")
        return original(origins, destinations, day, request, **kwargs)

    live.search_many = broken
    manager.run(jid)
    partial = manager.get(jid)
    assert partial["status"] == "interrupted"
    assert partial["stage_kept"] == [1, 2]
    assert partial["empty_searches"] == 0
    before = len(live.calls)
    live.search_many = original
    manager.resume(jid)
    manager.run(jid)
    final = manager.get(jid)
    assert final["status"] == "complete"
    assert not final.get("stage_kept")
    assert without_times(final["results"]) == without_times(ref.get(ref_id)["results"])
    assert [c[:2] for c in live.calls[before:] if c[3] == inbound] == [
        ("BCN", "VCE") if inbound else ("VCE", "BCN")
    ]


def test_ahead_limits_work_when_first_result_stalls():
    calls = []
    with Ahead(range(200), calls.append, 3) as ahead:
        for _, get in ahead:
            get()
            time.sleep(0.02)
            break
    assert 1 <= len(calls) <= 3
