"""Google price insights: read only what Google states, and only for the trip it describes.

Synthetic pages below follow the shape measured on 2026-12-16 (slot 5 of ds:1);
they contain no real tokens or network calls.
"""

import base64
from dataclasses import replace

import pytest

from flightcore import price_insights as insights
from flightcore.flexible import fingerprint
from flightcore.flexible_jobs import PRICE_INSIGHT_CHECKS, JobManager
from flightcore.live_quotes import LiveBlocked, LiveQuotes
from flightcore.result_browser import ResultFilters, browse_results
from tests.test_flexible import (
    GOOGLE_ERROR_PAGE,
    make_manager,
    quote,
    request_spec,
    returning,
    row_for,
    shopping_html,
)

DAY_MS = 86_400_000
HISTORY = [[1792101600000 + n * DAY_MS, 70 - n] for n in range(10)]
OUTBOUND = fingerprint(quote())
LEGS = (("VCE", "BCN", "2026-10-02"), ("BCN", "VCE", "2026-10-04"))


def block(level=1, price=60, typical=80, difference=20, low=70, high=150, history=HISTORY):
    return [
        level,
        [None, price],
        [None, typical],
        [None, difference],
        [None, low],
        [None, high],
        1,
        None,
        None,
        None,
        [history],
        None,
        "Barcellona",
    ]


def airport(code):
    return [[code, 0], f"Aeroporto {code}"]


def payload(insight=None, legs=LEGS, rows=None, days=None):
    p = [None] * 32
    p[1] = [[[airport(a)], [airport(b)]] for a, b, _day in legs]
    p[2] = [rows if rows is not None else [row_for("VCE", "BCN", "2026-10-02", 60)]]
    p[5] = insight
    days = days or [legs[0][2], legs[-1][2]]
    token = b"\x10\x01" + b"".join(b"\x1a\x0a" + day.encode() for day in days)
    p[12] = [base64.b64encode(token).decode(), 0]
    return p


def record(level=1, price=60, fares=None, route_ok=True):
    return {
        "insight": insights.parse(payload(block(level=level, price=price))),
        "fares": {OUTBOUND: price} if fares is None else fares,
        "route_ok": route_ok,
        "checked_at": "2026-09-20T10:00:00+00:00",
    }


# Reading Google's block


def test_reads_level_range_difference_and_history():
    found = insights.parse(payload(block()))
    assert found == {
        "level": "low",
        "price": 60,
        "typical": 80,
        "difference": 20,
        "low": 70,
        "high": 150,
        "history": HISTORY,
    }
    assert insights.parse(payload(block(level=2)))["level"] == "typical"
    assert insights.parse(payload(block(level=3)))["level"] == "high"


@pytest.mark.parametrize(
    "difference,typical",
    [(-1, 80), (-4, 80), (15, 80)],  # Google's other values, or one that does not add up
)
def test_difference_is_kept_only_as_google_words_it(difference, typical):
    found = insights.parse(payload(block(difference=difference, typical=typical)))
    assert found["difference"] is None


@pytest.mark.parametrize(
    "broken",
    [
        None,
        "text",
        block(level=7),  # a level Google never named
        block(level="1"),
        block(low=200, high=100),
        block(history=[[1, "x"]]),
        block()[:6],
        [*block()[:1], 60, *block()[2:]],  # a price that is not [null, amount]
    ],
)
def test_missing_or_unexpected_block_is_no_data_never_a_guess(broken):
    assert insights.parse(payload(broken)) is None


def test_answer_must_be_for_the_same_airports_and_dates():
    assert insights.same_search(payload(block()), list(LEGS))
    assert not insights.same_search(payload(block(), days=["2026-10-02", "2026-10-05"]), list(LEGS))
    other = (("VCE", "BCN", "2026-10-02"), ("BCN", "TSF", "2026-10-04"))
    assert not insights.same_search(payload(block(), legs=other), list(LEGS))
    assert not insights.same_search([None] * 13, list(LEGS))
    one_way = [LEGS[0]]
    assert insights.same_search(payload(block(), legs=one_way, days=["2026-10-02"]), one_way)


# Judging one trip


def test_verdict_needs_the_same_flights_at_the_same_price_as_google():
    assert insights.judge(record(), 60, [OUTBOUND]) == {
        "status": "available",
        "level": "low",
        "price": 60,
        "typical": 80,
        "low": 70,
        "high": 150,
        "checked_at": "2026-09-20T10:00:00+00:00",
        "difference": 20,
    }
    # Same total, but Google's cheapest return ticket starts with another flight.
    other = insights.judge(record(fares={"other": 60}), 60, [OUTBOUND])
    assert other["status"] == "unavailable" and other["reason"] == insights.FLIGHT
    # These flights cost 66 on Google: Google's verdict is about 60, not this trip.
    dearer = insights.judge(record(fares={OUTBOUND: 66}), 66, [OUTBOUND])
    assert dearer["reason"] == insights.PRICE and dearer["google_price_of_flights"] == 66
    assert insights.judge(record(), 55, [OUTBOUND])["reason"] == insights.PRICE
    assert insights.judge(record(route_ok=False), 60, [OUTBOUND])["reason"] == insights.MISMATCH
    no_data = {**record(), "insight": None}
    assert insights.judge(no_data, 60, [OUTBOUND]) == {"status": "unavailable", "reason": "no_data"}


# Asking Google


def test_one_unfiltered_request_with_travelers_cabin_and_stops(monkeypatch):
    live, seen = LiveQuotes(), []

    def fetch(query):
        seen.append(query)
        return shopping_html(payload(block()))

    monkeypatch.setattr(live, "_fetch", fetch)
    r = request_spec(
        departure_min="17:00", baggage="cabin", adults=2, max_stops=1, exclude_basic_economy=True
    )
    found = live.price_insights(list(LEGS), r)
    assert found["insight"]["level"] == "low" and found["route_ok"]
    assert list(found["fares"].values()) == [60.0]  # Google's price of each listed outbound
    pb = seen[0].pb()
    assert [(leg.from_airport.airport, leg.to_airport.airport, leg.date) for leg in pb.data] == [
        ("VCE", "BCN", "2026-10-02"),
        ("BCN", "VCE", "2026-10-04"),
    ]
    # No time window, self-transfer or bag filter: Google drops insights with them.
    assert not any(leg.HasField("earliest_departure_hour") for leg in pb.data)
    assert not pb.HasField("baggage") and not pb.hide_separate_and_self_transfer
    assert {leg.max_stops for leg in pb.data} == {1} and pb.exclude_basic_economy
    assert len(pb.passengers) == 2
    # Cached: the same search is not asked again within the hour.
    assert live.price_insights(list(LEGS), r) is found and len(seen) == 1


def test_google_errors_are_retried_like_flight_searches(monkeypatch):
    monkeypatch.setattr("flightcore.live_quotes.time.sleep", lambda _seconds: None)
    live = LiveQuotes()
    pages = [GOOGLE_ERROR_PAGE, "<html>no data block</html>", shopping_html(payload(block()))]
    monkeypatch.setattr(live, "_fetch", lambda _query: pages.pop(0))
    assert live.price_insights(list(LEGS), request_spec())["insight"]["level"] == "low"
    assert not pages
    live, asked = LiveQuotes(), []

    def unreadable(query):
        asked.append(query)
        return "<html>captcha</html>"

    monkeypatch.setattr(live, "_fetch", unreadable)
    assert live.price_insights(list(LEGS), request_spec()) is None  # never fails a search
    assert len(asked) == 2  # asked once more, as a flight search: not twice over

    def blocked(_query):
        raise LiveBlocked("Google limitato")

    monkeypatch.setattr(live, "_fetch", blocked)
    with pytest.raises(LiveBlocked):
        live.price_insights(list(LEGS), request_spec())


# The search job


def test_after_the_search_each_trip_gets_googles_verdict(tmp_path):
    m, live, jid = make_manager(tmp_path)
    live.insight_records = {LEGS: record()}
    m.run(jid)
    job = m.public(jid)
    trip = job["results"][0]
    assert trip["price"] == 60
    assert trip["price_insight"]["status"] == "available"
    assert (trip["price_insight"]["level"], trip["price_insight"]["low"]) == ("low", 70)
    assert trip["price_insight"]["history"] == HISTORY  # only the visible page carries it
    assert job["groups"][0]["cheapest"]["price_insight"]["level"] == "low"
    assert "price_insights" not in job and "leg_insights" not in job


def test_a_trip_that_costs_more_than_googles_price_gets_no_level(tmp_path):
    m, live, jid = make_manager(tmp_path)
    live.insight_records = {LEGS: record(price=55, fares={OUTBOUND: 55})}
    m.run(jid)
    insight = m.public(jid)["results"][0]["price_insight"]
    assert insight["status"] == "unavailable" and insight["reason"] == "price_differs"
    assert "level" not in insight and insight["google"]["price"] == 55
    assert insight["history"] == HISTORY  # Google's search history stays visible in the details


def test_unanswered_open_jaw_and_baggage_trips_have_no_verdict(tmp_path):
    m, live, jid = make_manager(tmp_path)
    m.run(jid)  # FakeLive returns None: Google did not answer
    assert m.public(jid)["results"][0]["price_insight"]["reason"] == "not_checked"
    job = m.get(jid)
    job["status"] = "running"
    assert JobManager._trip_insight(job, next(iter(job["results"].values())))["reason"] == "pending"

    # With bag fees in the price Google gives no insights: nothing is asked.
    calls = len(live.insight_calls)
    assert m._fetch_price_insights(job, request_spec(baggage="cabin"))
    assert len(live.insight_calls) == calls
    job["request"]["baggage"] = "cabin"
    assert JobManager._trip_insight(job, next(iter(job["results"].values())))["reason"] == "baggage"

    open_jaw = {"outbound": quote(), "inbound": quote("MAD", "VCE", "2026-10-04"), "price": 60}
    assert JobManager._insight_legs(open_jaw) is None
    one_way = {"outbound": quote(), "inbound": None}
    assert JobManager._insight_legs(one_way) == ("VCE|BCN|2026-10-02", [LEGS[0]])


def test_one_way_search_asks_for_the_single_flight(tmp_path):
    m, live, jid = make_manager(tmp_path, request_spec(trip_type="one_way"))
    live.insight_records = {(LEGS[0],): record(price=30, fares={OUTBOUND: 30})}
    m.run(jid)
    assert live.insight_calls == [(LEGS[0],)]
    assert m.public(jid)["results"][0]["price_insight"]["level"] == "low"


def test_cheapest_dates_of_every_route_are_asked_first_up_to_the_cap(tmp_path):
    r = request_spec(end_date="2026-10-31", destinations=["BCN", "MAD"], departure_days=[4])
    m, live, jid = make_manager(tmp_path, r)
    m.run(jid)
    keys = {call[0][:2] for call in live.insight_calls[:2]}
    assert keys == {("VCE", "BCN"), ("VCE", "MAD")}
    assert len(live.insight_calls) == len(set(live.insight_calls)) <= PRICE_INSIGHT_CHECKS


def test_a_block_while_asking_insights_stops_the_search_resumably(tmp_path):
    m, live, jid = make_manager(tmp_path)
    original = live.price_insights

    def blocked(legs, request):
        live.block = True
        return original(legs, request)

    live.price_insights = blocked
    m.run(jid)
    job = m.public(jid)
    assert job["status"] == "blocked" and job["result_count"] == 1


# Asking for the outbound and the return separately


def test_legs_are_judged_one_by_one_and_kept_in_the_job(tmp_path):
    m, live, jid = make_manager(tmp_path)
    m.run(jid)
    trip_id = m.public(jid)["results"][0]["id"]
    back = fingerprint(returning())
    live.insight_records = {
        (LEGS[0],): record(price=30, fares={OUTBOUND: 30}),
        (LEGS[1],): record(level=2, price=25, fares={back: 30}),
    }
    calls = len(live.insight_calls)
    legs = m.leg_insights(jid, trip_id)
    assert legs["outbound"]["level"] == "low" and legs["outbound"]["history"] == HISTORY
    # Google's cheapest return flight is another one at 25: no verdict for this one at 30.
    inbound = legs["inbound"]
    assert (inbound["status"], inbound["reason"]) == ("unavailable", "price_differs")
    assert len(live.insight_calls) == calls + 2
    assert m.leg_insights(jid, trip_id) == legs and len(live.insight_calls) == calls + 2  # cached


def test_worker_saves_never_drop_leg_insights_written_by_the_api(tmp_path):
    m, _live, jid = make_manager(tmp_path)
    m.run(jid)
    job = m.get(jid)
    saved = m.get(jid)
    saved["leg_insights"] = {"VCE|BCN|2026-10-02": record()}
    m.save(saved)
    m._saved_at = 0.0
    m._progress(job)  # the worker's copy has no leg insights
    assert "VCE|BCN|2026-10-02" in m.get(jid)["leg_insights"]


def test_leg_insights_api(tmp_path, monkeypatch, frozen_today):
    from app import app
    from flightcore import flexible_api

    m, live, jid = make_manager(tmp_path)
    m.run(jid)
    monkeypatch.setattr(flexible_api, "manager", m)
    trip_id = m.public(jid)["results"][0]["id"]
    live.insight_records = {(LEGS[0],): record(price=30, fares={OUTBOUND: 30})}
    client = app.test_client()
    response = client.post(f"/api/search/jobs/{jid}/results/{trip_id}/price-insights/legs")
    assert response.status_code == 200
    assert response.json["outbound"]["level"] == "low"
    assert response.json["inbound"]["reason"] == "not_checked"
    live.block = True
    live.insight_records = {}
    m.save({**m.get(jid), "leg_insights": {}})
    response = client.post(f"/api/search/jobs/{jid}/results/{trip_id}/price-insights/legs")
    assert response.status_code == 503 and response.json["status"] == "unavailable"
    missing = client.post(f"/api/search/jobs/{jid}/results/nope/price-insights/legs")
    assert missing.status_code == 404


# Filtering and sorting by Google's verdict


def trip(trip_id, price, insight):
    outbound = replace_price(quote(), price)
    return {
        "id": trip_id,
        "price": price,
        "useful_minutes": 600,
        "outbound": outbound,
        "inbound": None,
        "needs_recheck": False,
        "price_insight": insight,
    }


def replace_price(q, price):
    return {**q, "price": price}


def verdict(level, price, typical):
    return {"status": "available", "level": level, "price": price, "typical": typical}


def test_deal_sort_puts_googles_low_prices_first_then_the_biggest_saving():
    trips = [
        trip("cheap-but-unknown", 20, {"status": "unavailable", "reason": "price_differs"}),
        trip("typical", 40, verdict("typical", 40, 45)),
        trip("low-small-saving", 60, verdict("low", 60, 70)),
        trip("low-big-saving", 90, verdict("low", 90, 180)),
        trip("high", 30, verdict("high", 30, 20)),
    ]
    order = [t["id"] for t in browse_results(trips, "deal")["results"]]
    assert order == ["low-big-saving", "low-small-saving", "typical", "high", "cheap-but-unknown"]
    assert browse_results(trips, "price")["results"][0]["id"] == "cheap-but-unknown"


def test_deal_filter_keeps_only_verified_levels():
    trips = [
        trip("unknown", 20, {"status": "unavailable", "reason": "pending"}),
        trip("typical", 40, verdict("typical", 40, 45)),
        trip("low", 60, verdict("low", 60, 70)),
        trip("high", 30, verdict("high", 30, 20)),
    ]
    low = browse_results(trips, filters=ResultFilters.parse({"deal": "low"}))
    assert [t["id"] for t in low["results"]] == ["low"]
    fair = browse_results(trips, filters=ResultFilters.parse({"deal": "not_high"}))
    assert {t["id"] for t in fair["results"]} == {"typical", "low"}
    assert browse_results(trips)["filtered_count"] == 4


def test_unknown_deal_filter_is_rejected(tmp_path, monkeypatch):
    from app import app
    from flightcore import flexible_api

    m, _live, jid = make_manager(tmp_path)
    m.run(jid)
    monkeypatch.setattr(flexible_api, "manager", m)
    client = app.test_client()
    assert client.get(f"/api/search/jobs/{jid}?deal=cheap").status_code == 400
    assert client.get(f"/api/search/jobs/{jid}?deal=low&sort=deal").status_code == 200


def test_progress_label_is_translated():
    from flightcore import i18n

    text = "Andamento prezzi Google: VCE → BCN · 2026-10-02"
    assert i18n.translate(text, "en") == "Google price trends: VCE → BCN · 2026-10-02"


def test_requests_keep_their_conditions_in_the_cache_key(monkeypatch):
    live, seen = LiveQuotes(), []
    monkeypatch.setattr(live, "_fetch", lambda q: seen.append(q) or shopping_html(payload(block())))
    r = request_spec()
    live.price_insights(list(LEGS), r)
    live.price_insights(list(LEGS), replace(r, adults=2))
    live.price_insights(list(LEGS), replace(r, seat="business"))
    assert len(seen) == 3


def test_ties_at_a_destinations_cheapest_price_come_before_dearer_routes():
    def trip(origin, destination, out, price):
        return {
            "price": price,
            "outbound": quote(origin, destination, out),
            "inbound": returning_from(destination, origin, out),
        }

    def returning_from(origin, destination, out):
        back = f"{out[:8]}{int(out[8:]) + 2:02d}"
        return quote(origin, destination, back)

    job = {
        "results": {
            str(n): t
            for n, t in enumerate(
                [
                    trip("VCE", "NAP", "2027-01-15", 30),
                    trip("VCE", "NAP", "2027-01-22", 30),  # same price, other weekend
                    trip("TSF", "NAP", "2027-01-15", 90),  # dearer route
                    trip("TSF", "GDN", "2027-01-15", 30),
                    trip("VCE", "NAP", "2027-01-29", 46),
                ]
            )
        }
    }
    order = JobManager._by_route_then_price(job, JobManager._round_trip_key)
    assert [key[:18] for key in order] == [
        "TSF|GDN|2027-01-15",  # every destination's cheapest trip first
        "VCE|NAP|2027-01-15",
        "VCE|NAP|2027-01-22",  # then the ties a destination is shown with
        "TSF|NAP|2027-01-15",  # then the cheapest dates of the other routes
        "VCE|NAP|2027-01-29",  # then the rest
    ]
