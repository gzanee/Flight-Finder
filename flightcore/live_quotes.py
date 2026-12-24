"""Strict Google shopping quotes: fast-flights query + fli row decoder.

No library files are modified. A schema mismatch is an error, never an empty route.
Google shopping availability is not an airline ticketing guarantee.
"""

from __future__ import annotations

import base64
import collections
import contextlib
import json
import logging
import math
import os
import queue
import re
import threading
import time
from copy import deepcopy
from datetime import datetime, timezone

from . import price_insights as insights
from .flexible import (
    MAX_AIRPORTS_PER_SEARCH,
    airports_per_search,
    fingerprint,
    local_instant,
    pair_batches,
)
from .quote_store import QuoteStore

logger = logging.getLogger(__name__)

QUOTE_TTL = 300
# A page fetched ahead of its turn by the same search (see JobManager) is used
# up to this old: a search already spans tens of minutes.
PREFETCH_TTL = 900
WAITED = object()  # `_once` result: another caller fetched it, read the cache
# Price insights describe weeks of prices: an hour-old answer is still current.
INSIGHT_TTL = 3600
CACHE_LIMIT = 2000
HTTP_OK = 200
HOURS_PER_DAY = 24
NETWORK_RETRIES = 2
# Google sometimes answers 200 with an ErrorResponse (status 13, INTERNAL) for
# a query that succeeds when repeated. Measured 2026-10-30 on one route: 6/15 at
# 0.3 s, 3/15 at 2 s, also with a fresh client. Errors come in bursts, so back
# off exponentially (2, 4, 8, 16, 30 s) rather than retrying within the burst.
GOOGLE_ERROR_RETRIES = 5
MAX_GOOGLE_ERROR_WAIT = 30
MISSING_DATA_RETRIES = 1
MISSING_DATA_WAIT = 2.0
# Measured 2026-10-20 from a residential IT IP: 300 consecutive searches at
# 0.3 s showed no 429 and the same empty routes as at 1.5 s. Below that floor
# nothing was tested, so it is not allowed.
DEFAULT_REQUEST_INTERVAL = 0.3
MIN_REQUEST_INTERVAL = 0.3
MAX_REQUEST_INTERVAL = 10.0
# Requests in flight at once, each on its own connection and each waiting the
# interval above after its response, under one cap on starts per second.
# Measured 2026-12-16 on 100 identical single-route searches (residential IT IP):
# 1 in flight 121-158 s; 2 in flight 31-62 s with no more retries and no failed
# search; 3 never faster than 2; 5 made Google answer 21 times with its home page
# instead of results (load shedding) and lost 3 searches. 3 is the most allowed.
DEFAULT_CONCURRENCY = 2
MAX_CONCURRENCY = 3
# Two in flight peaked at 3.2 requests/s: the cap only stops bursts.
DEFAULT_MAX_RATE = 4.0
MAX_RATE = 10.0
# Adaptive start rate. Google has windows of 10-15 minutes in which most
# answers are its temporary error (measured 2026-12-16 at 1 and at 3 requests/s
# alike): when 8 of the last 20 answers fail, halve the rate (at most every 5 s,
# down to 1/s, about the serial pace Google always accepted); while at most 3
# of the last 20 fail, add 0.25/s. A floor of 0.5/s held a whole run at the
# floor on 2026-12-16 with 9% errors, slower than the serial search.
RATE_WINDOW = 20
RATE_SLOW_DOWN_ERRORS = 8
RATE_SPEED_UP_ERRORS = 3
MIN_ADAPTIVE_RATE = 1.0
RATE_STEP = 0.25
RATE_DOWN_EVERY = 5.0
# When Google fails nearly everything, every request waits this long, then the
# count restarts. Counted on first requests of pages not already failing:
# retries of a stubborn page say nothing about the others. On 2026-12-16 first
# requests failed 11% of the time, and 50-90% in Google's bad stretches.
GLOBAL_PAUSE_ERRORS = 14  # of the last RATE_WINDOW first requests
GLOBAL_PAUSE = 30.0
RATE_UP_EVERY = 2.0
# Response time plus parsing, per search, on top of the interval. Measured
# 2026-11-12: 0.42 s for one route, 0.75 s for a page with up to 10x2 airports.
REQUEST_OVERHEAD = 0.45
BATCH_REQUEST_OVERHEAD = 0.75
PROTOBUF_LENGTH_DELIMITED = 2
FROM_AIRPORT_FIELD, TO_AIRPORT_FIELD, LEGS_FIELD = 13, 14, 3


def request_interval():
    """Return the serial Google request interval, with a conservative floor."""
    try:
        configured = float(os.getenv("FLIGHT_FINDER_GOOGLE_INTERVAL", DEFAULT_REQUEST_INTERVAL))
    except (TypeError, ValueError):
        configured = DEFAULT_REQUEST_INTERVAL
    if not math.isfinite(configured):
        configured = DEFAULT_REQUEST_INTERVAL
    return min(MAX_REQUEST_INTERVAL, max(MIN_REQUEST_INTERVAL, configured))


def _setting(name, default, low, high, kind=float):
    try:
        value = kind(os.getenv(name, default))
    except (TypeError, ValueError):
        value = default
    if not math.isfinite(value):
        value = default
    return min(high, max(low, value))


def concurrency():
    """Google requests allowed in flight at once (1 = strictly serial)."""
    name = "FLIGHT_FINDER_GOOGLE_CONCURRENCY"
    return _setting(name, DEFAULT_CONCURRENCY, 1, MAX_CONCURRENCY, int)


def max_rate():
    """Cap on Google requests started per second, whatever the concurrency."""
    return _setting("FLIGHT_FINDER_GOOGLE_MAX_RATE", DEFAULT_MAX_RATE, 0.1, MAX_RATE)


def seconds_per_search(request):
    """Expected wall time per Google request for this kind of search, in parallel."""
    overhead = BATCH_REQUEST_OVERHEAD if airports_per_search(request) > 1 else REQUEST_OVERHEAD
    return max((request_interval() + overhead) / concurrency(), 1 / max_rate())


def _varint(number):
    out = bytearray()
    while True:
        number, low = number >> 7, number & 0x7F
        out.append(low | (0x80 if number else 0))
        if not number:
            return bytes(out)


def _protobuf_field(number, payload):
    tag = _varint((number << 3) | PROTOBUF_LENGTH_DELIMITED)
    return tag + _varint(len(payload)) + payload


class AirportGroupQuery:
    """A fast-flights one-way query whose leg lists several airports per side.

    fast-flights models one airport per side, while Google's `tfs` field
    repeats the airport message. The leg is re-encoded with every airport, in
    field order; with one airport per side the bytes equal fast-flights' own.
    """

    def __init__(self, query, origins, destinations):
        from fast_flights.pb.flights_pb2 import Airport

        self.query, self.origins, self.destinations = query, tuple(origins), tuple(destinations)
        info = query.pb()
        leg = info.data[0]
        leg.ClearField("from_airport")
        leg.ClearField("to_airport")
        encoded_leg = leg.SerializeToString() + b"".join(
            _protobuf_field(field, Airport(airport=code).SerializeToString())
            for field, codes in (
                (FROM_AIRPORT_FIELD, self.origins),
                (TO_AIRPORT_FIELD, self.destinations),
            )
            for code in codes
        )
        del info.data[:]
        self._tfs = base64.b64encode(
            _protobuf_field(LEGS_FIELD, encoded_leg) + info.SerializeToString()
        ).decode()

    def pb(self):
        return self.query.pb()

    def params(self):
        return {**self.query.params(), "tfs": self._tfs}

    def url(self):
        return self.query.url().replace(self.query.to_str(), self._tfs)


class LiveUnavailable(RuntimeError):
    pass


class LiveBlocked(LiveUnavailable):
    pass


class LiveTransient(LiveUnavailable):
    pass


CONSENT_STOP = (
    "Google chiede il consenso ai cookie e non è stato possibile rifiutarlo "
    "automaticamente. Ricerca fermata: nessuna pagina è stata letta come zero voli."
)


class LiveConsent(LiveBlocked):
    """Google showed its cookie consent page even with renewed cookies.

    Never read as "no flights": every request would get the same page, so the
    search stops with an explicit message instead of asking on.
    """


class LiveMissingData(LiveUnavailable):
    """A 200 page without readable flight data: came back on a plain retry when measured.

    Asked once more; never read as "no flights".
    """


class MissingScript(LiveMissingData):
    """Neither HTML lookup could find a flight data block."""


class IncompletePage(LiveMissingData):
    """The data exists, but neither result slot was sent."""


class ServicePause(LiveUnavailable):
    """Local safeguard, distinct from an explicit HTTP block."""


OUTAGE_LIMIT = 12
OUTAGE_WAIT = 120
OUTAGE_MESSAGE = (
    "Troppe risposte Google incomplete di seguito. Attendi due minuti e premi Riprendi."
)
SHORT_MESSAGE = "Google ha restituito dati incompleti. Tratta da verificare."


class LiveQuotes:
    def __init__(self, *, cache_path=None):
        self._store = QuoteStore(cache_path, QUOTE_TTL) if cache_path else None
        self._cache = {}
        self._insights = {}
        self._lock = threading.Lock()
        self.request_interval = request_interval()
        self.concurrency = concurrency()
        self.max_rate = self.rate = max_rate()
        self.start_spacing = 1 / self.rate
        self._outcomes = collections.deque(maxlen=RATE_WINDOW)
        self._first_outcomes = collections.deque(maxlen=RATE_WINDOW)
        self._failing = collections.OrderedDict()  # pages whose last answer failed
        self._local = threading.local()  # `ahead`: fetching before the page's turn
        self._rate_changed = 0.0
        self._inflight = {}
        self._round_trips = {}
        # One slot per request in flight: its connection and when it may send again.
        self._slots = queue.LifoQueue()
        for _ in range(self.concurrency):
            self._slots.put({"client": None, "next": 0.0})
        self._start_lock = threading.Lock()
        self._next_start = 0.0
        self.blocked_until = 0.0
        self._incomplete_streak = 0
        self._pause_until = 0.0
        # Counters since start, read by the job to report its own requests.
        self.stats = dict.fromkeys(
            (
                "http",
                "network_retries",
                "google_retries",
                "unreadable",
                "short_payload",
                "missing_script",
                "invalid_payload",
                "outage_stops",
                "global_pauses",
                "blocked",
                "http_errors",
                "slow_downs",
                "shared",
                "consent_pages",
                "disk_hits",
            ),
            0,
        )
        self.stats["lowest_rate"] = self.rate

    def _count(self, name):
        with self._lock:
            self.stats[name] += 1

    def search(self, origin, destination, day, request, inbound=False, fresh=False):
        """Live one-way quotes of one route on one day."""
        found = self.search_many((origin,), (destination,), day, request, inbound, fresh)
        return found[(origin, destination)]

    # Identical concurrent requests (a page fetched ahead and the same page
    # needed now) are sent once: the others wait for its answer.
    shares_results = True

    def search_many(self, origins, destinations, day, request, inbound=False, fresh=False):
        """Live one-way quotes of every origin-destination pair, by pair.

        The pairs share one Google request when that loses no offer (see
        `airports_per_search`); each pair is cached as its own search.
        """
        return self._search_many(origins, destinations, day, request, inbound, fresh, QUOTE_TTL)

    def prefetch_many(self, origins, destinations, day, request, inbound=False):
        """Fetch pages a running search will need soon; errors are left for that turn."""
        self._local.ahead = True  # one attempt: a failure is left for the page's turn
        try:
            with contextlib.suppress(LiveUnavailable):
                self._search_many(origins, destinations, day, request, inbound, False, PREFETCH_TTL)
        finally:
            self._local.ahead = False

    def _search_many(self, origins, destinations, day, request, inbound, fresh, ttl):
        pairs = [(o, d) for o in origins for d in destinations if o != d]
        keys = {pair: self._key(*pair, day, request, inbound) for pair in pairs}
        results = {} if fresh else self._cached(keys, pairs)
        missing = [pair for pair in pairs if pair not in results]
        size = min(airports_per_search(request), MAX_AIRPORTS_PER_SEARCH)
        for group in pair_batches(missing, size):
            group_pairs = [(o, d) for o in group[0] for d in group[1] if o != d]

            def fetch(group=group):
                found = self._request_group(*group, day, request, inbound)
                if self._store:
                    self._store.save(keys, found)
                partial = any(result["unverified"] for result in found.values())
                with self._lock:
                    for pair, result in found.items():
                        if partial and not result["quotes"]:
                            self._cache.pop(keys[pair], None)
                            continue
                        if len(self._cache) >= CACHE_LIMIT:
                            self._cache.pop(next(iter(self._cache)))
                        # Kept until this age: a page fetched ahead lives longer.
                        self._cache[keys[pair]] = (time.monotonic() + ttl, result)
                return found

            # A manual recheck must not share a speculative fetch.
            kind = "recheck" if fresh else "search"
            found = self._once((kind, *(keys[p] for p in group_pairs)), fetch)
            if found is WAITED:  # fetched meanwhile by another caller: read it
                found = self._cached(keys, group_pairs)
                if len(found) < len(group_pairs):  # that caller failed: ask ourselves
                    found = fetch()
            results.update(found)
        return {pair: results[pair] for pair in pairs}

    def _cached(self, keys, pairs):
        now, found = time.monotonic(), {}
        with self._lock:
            for pair in pairs:
                hit = self._cache.get(keys[pair])
                if hit and now < hit[0]:  # (expires, result)
                    found[pair] = hit[1]
        if self._store:
            hits = self._store.load({p: keys[p] for p in pairs if p not in found})
            found.update(hits)
            with self._lock:
                self.stats["disk_hits"] += len(hits)
        return found

    def _once(self, key, fetch):
        """Run `fetch` unless the same key is in flight; then wait and return WAITED."""
        with self._lock:
            event = self._inflight.get(key)
            if event is None:
                event = self._inflight[key] = threading.Event()
                owner = True
            else:
                owner = False
                self.stats["shared"] += 1
        if not owner:
            event.wait()
            return WAITED
        try:
            return fetch()
        finally:
            with self._lock:
                self._inflight.pop(key, None)
            event.set()

    def _outcome(self, ok, page=None):
        """Adapt the start rate to Google's answers (see RATE_WINDOW and GLOBAL_PAUSE)."""
        with self._start_lock:
            self._outcomes.append(ok)
            errors, now = self._outcomes.count(False), time.monotonic()
            if page is None or page not in self._failing:
                self._first_outcomes.append(ok)
            if page is not None:
                self._failing.pop(page, None)
                if not ok:
                    self._failing[page] = True
                    if len(self._failing) > CACHE_LIMIT:
                        self._failing.popitem(last=False)
            if not ok and self._first_outcomes.count(False) >= GLOBAL_PAUSE_ERRORS:
                # Same lock as `_pause_all`: hold every slot here.
                self._next_start = max(self._next_start, now + GLOBAL_PAUSE)
                self._first_outcomes.clear()
                self.stats["global_pauses"] += 1
                logger.warning("Google failing broadly: every request waits %.0f s", GLOBAL_PAUSE)
            floor = min(MIN_ADAPTIVE_RATE, self.max_rate)
            if (
                not ok
                and errors >= RATE_SLOW_DOWN_ERRORS
                and now - self._rate_changed >= RATE_DOWN_EVERY
                and self.rate > floor
            ):
                self.rate = max(floor, self.rate / 2)
                self._rate_changed = now
                self.stats["slow_downs"] += 1
                self.stats["lowest_rate"] = min(self.stats["lowest_rate"], self.rate)
                logger.info("Google errors: slowing down to %.2f requests/s", self.rate)
            elif (
                ok
                and len(self._outcomes) == RATE_WINDOW
                and errors <= RATE_SPEED_UP_ERRORS
                and now - self._rate_changed >= RATE_UP_EVERY
                and self.rate < self.max_rate
            ):
                self.rate = min(self.max_rate, self.rate + RATE_STEP)
                self._rate_changed = now
            self.start_spacing = 1 / self.rate

    @staticmethod
    def _key(origin, destination, day, request, inbound):
        prefix = "return" if inbound else "departure"
        return (
            origin,
            destination,
            day,
            getattr(request, prefix + "_min"),
            getattr(request, prefix + "_max"),
            request.adults,
            request.children,
            request.max_stops,
            request.allow_self_transfer,
            request.baggage,
            request.currency,
            request.infants,
            request.seat,
            tuple(request.airlines),
            request.exclude_basic_economy,
        )

    def _request_group(self, origins, destinations, day, request, inbound):
        """One Google request; a group Google cannot answer is retried pair by pair."""
        try:
            return self._request(origins, destinations, day, request, inbound)
        except (LiveBlocked, ServicePause, IncompletePage, MissingScript):
            # Missing flight data does not establish that the group is invalid.
            raise
        except LiveUnavailable:
            if len(origins) == len(destinations) == 1 or getattr(self._local, "ahead", False):
                raise
            logger.info(
                "Group search %s-%s %s failed; retrying each route", origins, destinations, day
            )
        found = {}
        for origin in origins:
            for destination in destinations:
                if origin != destination:
                    found.update(self._request((origin,), (destination,), day, request, inbound))
        return found

    @staticmethod
    def _leg(origin, destination, day, request, inbound):
        from fast_flights import FlightQuery

        prefix = "return" if inbound else "departure"
        lo, hi = getattr(request, prefix + "_min"), getattr(request, prefix + "_max")
        # Google accepts whole hours. Widen the upper bound before applying our
        # exact minute filter so 19:59 does not become a cutoff at 19:00.
        upper_hour = int(hi[:2]) + int(hi[3:] != "00")
        return FlightQuery(
            date=day,
            from_airport=origin,
            to_airport=destination,
            earliest_departure_hour=int(lo[:2]),
            latest_departure_hour=upper_hour if upper_hour < HOURS_PER_DAY else None,
            airlines=list(request.airlines) or None,
        )

    @staticmethod
    def _query(request, legs, trip):
        from fast_flights import Passengers, create_query

        return create_query(
            flights=legs,
            passengers=Passengers(
                adults=request.adults, children=request.children, infants_on_lap=request.infants
            ),
            seat=request.seat,
            trip=trip,
            currency=request.currency,
            language="it",
            max_stops=request.max_stops,
            carry_on_bags=(request.adults + request.children) if request.baggage == "cabin" else 0,
            checked_bags=(request.adults + request.children) if request.baggage == "checked" else 0,
            hide_separate_and_self_transfer=not request.allow_self_transfer,
            exclude_basic_economy=request.exclude_basic_economy,
        )

    def round_trip(self, origin, destination, out, back, request):
        """Single-ticket return fares (see `_round_trip`), asked once per search."""
        key = (
            "round_trip",
            origin,
            destination,
            out,
            back,
            request.return_min,
            request.return_max,
            *self._key("", "", "", request, False),
        )
        while True:
            with self._lock:
                hit = self._round_trips.get(key)
            if hit and time.monotonic() - hit[0] < PREFETCH_TTL:
                return hit[1]
            fetch = lambda: self._round_trip(origin, destination, out, back, request)  # noqa: E731
            found = self._once(key, fetch)
            if found is WAITED:
                with self._lock:
                    if key in self._round_trips:
                        continue  # fetched by the caller we waited for
                return fetch()
            if found is None:  # unreadable: not kept, asked again next time
                return None
            with self._lock:
                if len(self._round_trips) >= CACHE_LIMIT:
                    self._round_trips.pop(next(iter(self._round_trips)))
                self._round_trips[key] = (time.monotonic(), found)
            return found

    def prefetch_round_trip(self, origin, destination, out, back, request):
        with contextlib.suppress(LiveUnavailable):
            self.round_trip(origin, destination, out, back, request)

    def _round_trip(self, origin, destination, out, back, request):
        """Single-ticket return fares for one route and pair of dates.

        Google lists each outbound with the cheapest round trip that starts
        with it: {outbound fingerprint: that total}. The return it implies is
        not named, so this is a "from" price. None when the page cannot be
        read: a comparison is never worth stopping a finished search for.
        """
        legs = [
            self._leg(origin, destination, out, request, False),
            self._leg(destination, origin, back, request, True),
        ]
        query = self._query(request, legs, "round-trip")
        try:
            quotes, _rejected = decode(self._fetch(query), request, query.url(), legs=2)
        except (LiveBlocked, ServicePause):
            raise
        except LiveUnavailable:
            return None
        fares = {}
        for quote in quotes:
            ends = (quote["segments"][0]["from_code"], quote["segments"][-1]["to_code"])
            if ends == (origin, destination):
                key = fingerprint(quote)
                fares[key] = min(quote["price"], fares.get(key, quote["price"]))
        return fares

    def _request(self, origins, destinations, day, request, inbound):
        leg = self._leg(origins[0], destinations[0], day, request, inbound)
        query = self._query(request, [leg], "one-way")
        if len(origins) > 1 or len(destinations) > 1:
            query = AirportGroupQuery(query, origins, destinations)
        quotes, rejected = self._read_page(
            query,
            lambda html: decode(html, request, query.url(), expected_route=(origins, destinations)),
            f"{'+'.join(origins)}-{'+'.join(destinations)} {day}",
        )
        by_pair = {(o, d): [] for o in origins for d in destinations if o != d}
        for quote in quotes:
            pair = (quote["segments"][0]["from_code"], quote["segments"][-1]["to_code"])
            if pair in by_pair:
                by_pair[pair].append(quote)
            else:
                rejected += 1  # an offer for airports nobody asked about
        # A row that could not be decoded belongs to an unknown pair: count it
        # once, and call no pair of this request empty.
        return {
            pair: {
                "quotes": found,
                "unverified": rejected if index == 0 else 0,
                "empty": not found and not rejected,
            }
            for index, (pair, found) in enumerate(by_pair.items())
        }

    def _observe_page(self, reason=None):
        with self._start_lock:
            if reason is None:
                self._incomplete_streak = 0
                return
            self.stats[reason] += 1
            self._incomplete_streak += 1
            if self._incomplete_streak >= OUTAGE_LIMIT:
                self._incomplete_streak = 0
                self._pause_until = time.monotonic() + OUTAGE_WAIT
                self.stats["outage_stops"] += 1
                raise ServicePause(OUTAGE_MESSAGE)

    def _check_pause(self):
        if time.monotonic() < self._pause_until:
            raise ServicePause(OUTAGE_MESSAGE)

    def _read_page(self, query, read, label):
        """Fetch and read one page, waiting out Google's transient error responses.

        A page without its data block is asked once more: measured on
        2026-12-16 it came back complete on a plain retry. A second one is
        an error as before (consent, block or changed format). A page fetched
        ahead of its turn gets one attempt: its turn asks again.
        """
        missing = errors = 0
        ahead = getattr(self._local, "ahead", False)
        while True:
            html = self._fetch(query)
            try:
                result = read(html)
            except LiveMissingData as exc:
                reason = "missing_script" if isinstance(exc, MissingScript) else "invalid_payload"
                if isinstance(exc, IncompletePage):
                    reason = "short_payload"
                logger.info("Unreadable response for %s (%s, %d chars)", label, reason, len(html))
                self._outcome(False, label)
                self._count("unreadable")
                self._observe_page(reason)
                missing += 1
                if missing > MISSING_DATA_RETRIES or ahead:
                    raise
                logger.info("Retrying unreadable response for %s", label)
                self._pause_all(MISSING_DATA_WAIT)
            except LiveTransient:
                self._outcome(False, label)
                if errors == GOOGLE_ERROR_RETRIES or ahead:
                    raise
                errors += 1
                self._count("google_retries")
                logger.info(
                    "Google error response for %s; retry %d/%d", label, errors, GOOGLE_ERROR_RETRIES
                )
                time.sleep(min(MAX_GOOGLE_ERROR_WAIT, 2**errors))
            else:
                self._observe_page()
                self._outcome(True, label)
                return result

    def price_insights(self, legs, request):
        """Google's price insights for one search of these legs, without filters.

        `legs` is [(origin, destination, day)]: two legs ask for a return
        ticket, one for a one-way flight. Google gives insights only for a
        search without time, self-transfer and baggage filters, so only the
        travelers, cabin, currency, stops and basic-economy choice are sent.
        Returns {"insight", "fares", "route_ok", "checked_at"}: `fares` maps the
        flights Google lists (for a return ticket, its outbounds) to their
        price. None when the page cannot be read: insights never stop a search.
        """
        key = (tuple(legs), *self._key("", "", "", request, False)[5:])
        now = time.monotonic()
        with self._lock:
            hit = self._insights.get(key)
            if hit and now - hit[0] < INSIGHT_TTL:
                return hit[1]
        query = insight_query(request, legs)
        origin, destination = legs[0][0], legs[0][1]

        def read(html):
            payload = shopping_payload(html)
            quotes, _rejected = decode(html, request, query.url(), legs=len(legs))
            fares = {}
            for quote in quotes:
                if (quote["segments"][0]["from_code"], quote["segments"][-1]["to_code"]) == (
                    origin,
                    destination,
                ):
                    flight = fingerprint(quote)
                    fares[flight] = min(quote["price"], fares.get(flight, quote["price"]))
            return {
                "insight": insights.parse(payload),
                "fares": fares,
                "route_ok": insights.same_search(payload, legs),
                "checked_at": datetime.now(timezone.utc).isoformat(),
            }

        label = " / ".join(f"{a}-{b} {day}" for a, b, day in legs)
        # `_read_page` already asks a page without data once more.
        try:
            record = self._read_page(query, read, label)
        except (LiveBlocked, ServicePause):
            raise
        except LiveUnavailable as exc:
            logger.info("No price insights for %s: %s", label, exc)
            return None
        with self._lock:
            if len(self._insights) >= CACHE_LIMIT:
                self._insights.pop(next(iter(self._insights)))
            self._insights[key] = (time.monotonic(), record)
        return record

    def _fetch(self, query):
        """One Google page, within the concurrency and the start-rate cap.

        Each slot waits the request interval after its own response and keeps
        its own connection; starts are spaced over all slots. A 403/429 stops
        every slot and is never retried.
        """
        if time.monotonic() < self.blocked_until:
            raise LiveBlocked("Google limita le richieste. Ricerca fermata; riprova più tardi.")
        self._check_pause()
        slot = self._slots.get()
        try:
            return self._fetch_in(slot, query)
        finally:
            self._slots.put(slot)

    def _pause_all(self, seconds):
        """Hold every slot's next start: Google served a page without data under load."""
        with self._start_lock:
            self._next_start = max(self._next_start, time.monotonic() + seconds)

    def _wait_turn(self, slot):
        wait = slot["next"] - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        with self._start_lock:
            start = max(time.monotonic(), self._next_start)
            self._next_start = start + self.start_spacing
        wait = start - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        if time.monotonic() < self.blocked_until:
            raise LiveBlocked("Google limita le richieste. Ricerca fermata; riprova più tardi.")

    def _fetch_in(self, slot, query):
        """A page that is not Google's cookie consent page.

        A consent page means Google no longer takes our cookies: renew them
        once (single flight, in ``consent.renew``) and ask again. A second
        consent page, or a renewal that fails, stops the search.
        """
        from .consent import ConsentError, is_consent_page, renew

        for attempt in range(2):
            text = self._get(slot, query)
            if not is_consent_page(text):
                return text
            self._count("consent_pages")
            rejected = slot.get("cookies") or {}
            slot["client"] = None
            if attempt:
                break
            try:
                renew(rejected)
            except ConsentError as exc:
                logger.warning("Google asked for cookie consent; could not reject it: %s", exc)
                raise LiveConsent(CONSENT_STOP) from exc
            logger.info("Google asked for cookie consent; cookies renewed, asking once more")
        logger.warning("Google asked for cookie consent again with renewed cookies")
        raise LiveConsent(CONSENT_STOP)

    def _get(self, slot, query):
        import primp

        from .consent import get_cookies

        self._wait_turn(slot)
        for attempt in range(NETWORK_RETRIES + 1):
            try:
                # Reuse the slot's connection: a new TLS handshake per search
                # costs 0.1-0.2 s. Only the thread holding the slot uses it.
                if slot["client"] is None:
                    slot["cookies"] = get_cookies()
                    slot["client"] = primp.Client(
                        impersonate="chrome",
                        timeout=25,
                        cookie_store=True,
                        cookies=slot["cookies"],
                    )
                self._check_pause()
                self._count("http")
                response = slot["client"].get(
                    "https://www.google.com/travel/flights", params=query.params()
                )
                break
            except (primp.RequestError, OSError) as exc:
                slot["client"] = None
                self._count("network_retries")
                if attempt == NETWORK_RETRIES:
                    logger.warning(
                        "Google network request failed after %d attempts (%s: %s)",
                        attempt + 1,
                        type(exc).__name__,
                        exc,
                    )
                    raise LiveUnavailable(
                        "Connessione a Google non riuscita dopo vari tentativi. "
                        "Puoi premere Riprendi."
                    ) from exc
                # A reset is often a stale HTTP/2 connection. The client was
                # dropped above; wait briefly. This does not retry a 403/429.
                retry_wait = 1.5 * (attempt + 1)
                logger.info(
                    "Google network request failed (%s); retry %d/%d in %.1fs",
                    type(exc).__name__,
                    attempt + 1,
                    NETWORK_RETRIES,
                    retry_wait,
                )
                time.sleep(retry_wait)
                self._wait_turn(slot)
        text = response.text
        # Schedule the slot's next request after the complete exchange,
        # including retries, so a slow/retried call cannot create a burst.
        slot["next"] = time.monotonic() + self.request_interval
        if response.status_code in (403, 429) or "unusual traffic" in text[:6000].lower():
            slot["client"] = None
            self.blocked_until = time.monotonic() + 900
            self._count("blocked")
            raise LiveBlocked("Google ha limitato le richieste. Nessun tentativo automatico.")
        if response.status_code != HTTP_OK:
            self._count("http_errors")
            raise LiveUnavailable(f"Google ha risposto HTTP {response.status_code}.")
        return text


def _is_empty_shopping_response(payload, expected_route, legs=1):
    """Recognize null result groups only inside the observed shopping envelope.

    Google emits both [null] groups and entirely null groups for no matches.
    In the latter case require the success header, resolved airport pair,
    filter metadata and search context. A bare/truncated list is not evidence
    of an empty search. Slot 6 can contain suggestions for OTHER travel dates;
    those must never be treated as offers for the requested date. A return
    search (`legs` 2) resolves one airport pair per leg.
    """
    try:
        header, locations, filters, context = (payload[0], payload[1], payload[7], payload[12])
        # Check the airports Google resolved at either end against the ones
        # actually requested (the first leg's), and that every leg has some.
        ends = [
            ([airport[0][0] for airport in departure], [airport[0][0] for airport in arrival])
            for departure, arrival in locations
        ]
        origins, destinations = ends[0]
        return (
            len(locations) == legs
            and all(start and end for start, end in ends)
            and all(
                isinstance(code, str) and re.fullmatch(r"[A-Z0-9]{3}", code)
                for start, end in ends
                for code in start + end
            )
            and (
                expected_route is None
                or (set(origins), set(destinations))
                == tuple({side} if isinstance(side, str) else set(side) for side in expected_route)
            )
            and isinstance(header, list)
            and type(header[2]) is int
            and header[2] == 0
            and isinstance(header[1], list)
            and bool(header[1])
            and isinstance(filters, list)
            and bool(filters)
            and isinstance(context, list)
            and len(context) == 2  # noqa: PLR2004 - token/status pair
            and isinstance(context[0], str)
            and bool(context[0])
            and type(context[1]) is int
            and context[1] == 0
            and payload[23] == 1
        )
    except (IndexError, KeyError, TypeError, ValueError, AttributeError):
        return False


def shopping_payload(html):
    """The `ds:1` data block of a Google Flights page, as Python lists."""
    from selectolax.lexbor import LexborHTMLParser

    tree = LexborHTMLParser(html)
    script = tree.css_first(r"script.ds\:1")
    if script is None:
        # Only read inline data. Never execute JS or make an extra HTTP request.
        from fli.search._tfs import extract_payload

        for node in tree.css("script"):
            body = node.text().strip()
            if not body.startswith("AF_initDataCallback(") or "ds:1" not in body:
                continue
            if "travel.frontend.flights.ErrorResponse" in body:
                raise LiveTransient(
                    "Google ha restituito un errore temporaneo anche dopo vari tentativi. "
                    "Puoi premere Riprendi."
                )
            payload = extract_payload(body)
            if isinstance(payload, list):
                logger.info("Read ds:1 from an inline callback without the CSS class")
                return payload
        raise MissingScript("Pagina Google senza dati voli: consenso, blocco o formato cambiato.")
    if "travel.frontend.flights.ErrorResponse" in script.text():
        raise LiveTransient(
            "Google ha restituito un errore temporaneo anche dopo vari tentativi. "
            "Puoi premere Riprendi."
        )
    try:
        return json.loads(script.text().split("data:", 1)[1].rsplit(",", 1)[0])
    except (ValueError, IndexError) as exc:
        raise LiveMissingData(
            "Risposta Google non riconosciuta: non equivale a zero voli."
        ) from exc


def decode(html, request, url, *, expected_route=None, legs=1):  # noqa: PLR0912 - validate the observed wire format
    from fli.search._decoders import parse_flight_row

    payload = shopping_payload(html)
    if isinstance(payload, list) and len(payload) == 2:  # noqa: PLR2004 - header and metadata only
        raise IncompletePage(SHORT_MESSAGE)
    try:
        if not isinstance(payload, list):
            raise ValueError("Invalid shopping envelope")
        rows = []
        found = False
        for slot in (2, 3):
            block = payload[slot]
            if block is None:
                continue
            if (
                isinstance(block, list)
                and block
                and (block[0] is None or isinstance(block[0], list))
            ):
                found = True
                rows.extend(block[0] or [])
            else:
                raise ValueError("Malformed shopping group")
        if not found and not _is_empty_shopping_response(payload, expected_route, legs):
            raise ValueError("No shopping rows")
    except (ValueError, TypeError, IndexError) as exc:
        raise LiveMissingData(
            "Risposta Google non riconosciuta: non equivale a zero voli."
        ) from exc
    # IATA codes can be reassigned. Use the names in this live response rather
    # than fli's static enum (which still labels W4 as the former LC Peru).
    try:
        airline_names = {item[0]: item[1] for item in payload[7][1][1]}
    except (TypeError, IndexError):
        airline_names = {}
    quotes, rejected, seen = [], 0, set()
    checked = datetime.now(timezone.utc).isoformat()
    for raw_row in rows:
        try:
            row = deepcopy(raw_row)
            # Google omits zero minute components; normalize before fli's decoder.
            for raw_segment in row[0][2]:
                for slot in (8, 10):
                    raw_time = raw_segment[slot]
                    if not isinstance(raw_time, list):
                        raise ValueError("Missing local time")
                    raw_segment[slot] = [(x or 0) for x in [*raw_time, 0, 0][:2]]
            result = parse_flight_row(row)
            if result.price is None or result.price <= 0 or result.currency != request.currency:
                raise ValueError("Missing live price or currency")
            if not result.booking_token or not result.legs:
                raise ValueError("Missing shopping evidence")
            segments = []
            for leg in result.legs:
                if not leg.flight_number or not leg.airline.name:
                    raise ValueError("Missing flight identity")
                segments.append(
                    {
                        "from_code": leg.departure_airport.name,
                        "to_code": leg.arrival_airport.name,
                        "departure": local_instant(
                            leg.departure_datetime, leg.departure_airport.name
                        ).isoformat(),
                        "arrival": local_instant(
                            leg.arrival_datetime, leg.arrival_airport.name
                        ).isoformat(),
                        "airline_code": leg.airline.name,
                        "airline_name": airline_names.get(leg.airline.name)
                        or (
                            raw_row[0][1][0] if len(raw_row[0][1] or []) == 1 else leg.airline.name
                        ),
                        "flight_number": leg.flight_number,
                        "duration_min": leg.duration,
                    }
                )
            quote = {
                "segments": segments,
                "price": float(result.price),
                "currency": result.currency,
                "duration_min": result.duration,
                "self_transfer": result.self_transfer,
                "checked_at": checked,
                "verification": "google_live",
                "airline_verified": False,
                "baggage": request.baggage,
                "baggage_basis": "google_search_filter",
                "travelers": request.adults + request.children + request.infants,
                "seat": request.seat,
                "booking_url": url,
            }
            key = fingerprint(quote)
            if key not in seen:
                seen.add(key)
                quotes.append(quote)
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            rejected += 1
    return quotes, rejected


def insight_query(request, legs):
    """Google search for price insights: the trip's legs and travelers, no other filter.

    Time windows, self-transfer and baggage filters make Google drop the
    insights (measured 2026-12-16); stops and basic economy keep them.
    """
    from fast_flights import FlightQuery, Passengers, create_query

    return create_query(
        flights=[FlightQuery(date=day, from_airport=a, to_airport=b) for a, b, day in legs],
        passengers=Passengers(
            adults=request.adults, children=request.children, infants_on_lap=request.infants
        ),
        seat=request.seat,
        trip="round-trip" if len(legs) == 2 else "one-way",  # noqa: PLR2004 - two legs
        currency=request.currency,
        language="it",
        max_stops=request.max_stops,
        exclude_basic_economy=request.exclude_basic_economy,
    )


def round_trip_url(trip, request):
    """Google Flights page for the same airports and dates as one A/R search.

    Its fares may differ from two one-way tickets; an open-jaw trip has none.
    """
    back = trip.get("inbound")
    if not back:
        return None
    out = trip["outbound"]["segments"]
    origin, destination = out[0]["from_code"], out[-1]["to_code"]
    if (back["segments"][0]["from_code"], back["segments"][-1]["to_code"]) != (destination, origin):
        return None
    from fast_flights import FlightQuery, Passengers, create_query

    query = create_query(
        flights=[
            FlightQuery(date=out[0]["departure"][:10], from_airport=origin, to_airport=destination),
            FlightQuery(
                date=back["segments"][0]["departure"][:10],
                from_airport=destination,
                to_airport=origin,
            ),
        ],
        passengers=Passengers(
            adults=request.adults, children=request.children, infants_on_lap=request.infants
        ),
        seat=request.seat,
        trip="round-trip",
        currency=request.currency,
        language="it",
        max_stops=request.max_stops,
    )
    return query.url()
