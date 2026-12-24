"""Google Flights price insights: read them, and decide when they describe a trip.

Google publishes, for some searches, whether the current cheapest price is low,
typical or high compared with the usual prices of that search, the usual price
range and the price history of the last weeks. They arrive in slot 5 of the
same `ds:1` block the flights come from, but only for a search without time,
self-transfer or baggage filters (measured 2026-12-16 on several routes).

Nothing here estimates a level. A value is shown only when Google gave it for
a search with the same airports, dates and travelers as the trip, and the trip
costs exactly what Google says is the current price of that search.
"""

from __future__ import annotations

import base64
import binascii

# Google's own codes. 3 was never observed (2026-12-16, 48 searches); it is the
# only remaining level and Google describes it as "high".
LEVELS = {1: "low", 2: "typical", 3: "high"}
# Sort order of the "best deal first" sort; unknown levels go last.
LEVEL_RANK = {"low": 0, "typical": 1, "high": 2}
# Slots of the insights block.
SLOT_LEVEL, SLOT_PRICE, SLOT_TYPICAL, SLOT_DIFFERENCE = 0, 1, 2, 3
SLOT_LOW, SLOT_HIGH, SLOT_HISTORY = 4, 5, 10
HISTORY_POINT = 2

# Why a trip shows no comparison. The page words them; the API keeps the code.
PENDING = "pending"  # the search is still asking Google
NOT_CHECKED = "not_checked"  # never asked (beyond the cap) or Google did not answer
NO_DATA = "no_data"  # Google answered without insights for this search
BAGGAGE = "baggage"  # Google gives no insights when bag fees are included
ROUTE = "route"  # open jaw or another return airport: not one return ticket
MISMATCH = "mismatch"  # the answer is for other airports or dates
FLIGHT = "flight_not_found"  # Google's results do not contain these flights
PRICE = "price_differs"  # Google's price is not the price of this trip


def _amount(value):
    """Google writes prices as [null, amount]; anything else is not a price."""
    if (
        isinstance(value, list)
        and len(value) == 2  # noqa: PLR2004 - [null, amount]
        and value[0] is None
        and type(value[1]) in (int, float)
    ):
        return value[1]
    raise ValueError("Unexpected price shape")


def parse(payload):
    """The insights of a `ds:1` payload, or None if Google sent none or another shape."""
    try:
        block = payload[5]
    except (IndexError, TypeError):
        return None
    if not isinstance(block, list) or len(block) <= SLOT_HISTORY:
        return None
    try:
        level = LEVELS.get(block[SLOT_LEVEL]) if type(block[SLOT_LEVEL]) is int else None
        price, typical = _amount(block[SLOT_PRICE]), _amount(block[SLOT_TYPICAL])
        low, high = _amount(block[SLOT_LOW]), _amount(block[SLOT_HIGH])
        difference = _amount(block[SLOT_DIFFERENCE])
        history = []
        raw_history = block[SLOT_HISTORY][0] if block[SLOT_HISTORY] else []
        for point in raw_history or []:
            if (
                not isinstance(point, list)
                or len(point) != HISTORY_POINT
                or type(point[0]) is not int
                or type(point[1]) not in (int, float)
            ):
                raise ValueError("Unexpected history point")
            history.append([point[0], point[1]])
    except (ValueError, TypeError, IndexError):
        return None
    if level is None or not 0 < low <= high or price <= 0 or typical <= 0:
        return None
    return {
        "level": level,
        "price": price,
        "typical": typical,
        # Google words it only as "X less than usual". It equals typical minus
        # price; other values (seen: -1, -2, -4 at or above the usual price)
        # are not shown by Google and are not shown here.
        "difference": difference if difference > 0 and difference == typical - price else None,
        "low": low,
        "high": high,
        "history": sorted(history),
    }


def answered_legs(payload):
    """Airports and dates Google says it searched, one (origins, destinations, date) per leg.

    Airports come from slot 1, dates from the search token of slot 12. None if
    either cannot be read: an answer we cannot place is not used.
    """
    try:
        legs = [
            (
                tuple(airport[0][0] for airport in leg[0]),
                tuple(airport[0][0] for airport in leg[1]),
            )
            for leg in payload[1]
        ]
        token = base64.b64decode(payload[12][0])
    except (IndexError, TypeError, KeyError, ValueError, binascii.Error):
        return None
    return legs, token


def same_search(payload, legs):
    """True if Google answered for exactly these legs: [(origin, destination, date)]."""
    answered = answered_legs(payload)
    if answered is None:
        return False
    airports, token = answered
    if airports != [((origin,), (destination,)) for origin, destination, _day in legs]:
        return False
    # The token repeats the dates in leg order; one search of another date
    # never contains this one.
    position = 0
    for _origin, _destination, day in legs:
        position = token.find(day.encode(), position)
        if position < 0:
            return False
        position += len(day)
    return True


def judge(record, price, flight_ids):
    """What Google's record says about a trip, or why it says nothing.

    `flight_ids` are the fingerprints Google's results are keyed by: the
    outbound of a return ticket, or the single flight of a one-way leg.
    """
    if record.get("route_ok") is False:
        return {"status": "unavailable", "reason": MISMATCH}
    insight = record.get("insight")
    if not insight:
        return {"status": "unavailable", "reason": NO_DATA}
    google = {key: insight[key] for key in ("level", "price", "typical", "low", "high")}
    google["checked_at"] = record.get("checked_at")
    fares = record.get("fares") or {}
    found = [fares[flight] for flight in flight_ids if flight in fares]
    if not found:
        return {"status": "unavailable", "reason": FLIGHT, "google": google}
    # Google's price for these flights, its current price for the search and
    # the trip price must all be the same amount.
    if min(found) != price or insight["price"] != price:
        return {
            "status": "unavailable",
            "reason": PRICE,
            "google": google,
            "google_price_of_flights": min(found),
        }
    return {
        "status": "available",
        **google,
        "difference": insight["difference"],
    }


def sort_key(trip):
    """Lowest Google level first, then the largest saving on the usual price."""
    insight = trip.get("price_insight") or {}
    if insight.get("status") != "available":
        return (len(LEVEL_RANK), 0.0)
    rank = LEVEL_RANK.get(insight["level"], len(LEVEL_RANK))
    saving = (insight["typical"] - insight["price"]) / insight["typical"]
    return (rank, -saving)
