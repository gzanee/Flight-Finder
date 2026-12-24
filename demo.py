"""Read-only portfolio demo: real result browsing over explicitly synthetic quotes."""

from __future__ import annotations

from datetime import datetime

from flask import Flask, render_template, request

from flightcore import i18n
from flightcore.flexible import SearchValidationError
from flightcore.result_browser import ResultFilters, browse_results

app = Flask(__name__)

# All dates, times and prices below are illustrative. No live provider is used.
SAMPLES = (
    ("01", "VCE", "BCN", 49, "20:00", "22:00", "16:00", "18:00"),
    ("02", "VCE", "BCN", 61, "18:00", "20:00", "22:00", "23:59"),
    ("03", "TSF", "BUD", 75, "19:00", "20:30", "20:30", "22:00"),
    ("04", "MAD", "CDG", 82, "18:30", "20:30", "21:30", "23:30"),
    ("05", "FCO", "PRG", 98, "18:00", "20:00", "21:00", "23:00"),
    ("06", "VCE", "BCN", 110, "17:00", "19:00", "21:00", "23:00"),
)
OUT_DATE = "2027-03-12"
BACK_DATE = "2027-03-14"
SORTS = {"price": "Lowest price", "useful": "Most time away", "duration": "Shortest flights"}


def leg(origin, destination, day, departure, arrival):
    start = datetime.fromisoformat(f"{day}T{departure}")
    end = datetime.fromisoformat(f"{day}T{arrival}")
    return {
        "duration_min": int((end - start).total_seconds() // 60),
        "segments": [
            {
                "from_code": origin,
                "to_code": destination,
                "departure": start.isoformat(),
                "arrival": end.isoformat(),
                "airline_code": "XX",
                "airline_name": "Illustrative carrier",
            }
        ],
    }


def sample_trips():
    trips = []
    for key, origin, destination, price, out, arrive, back, home in SAMPLES:
        outbound = leg(origin, destination, OUT_DATE, out, arrive)
        inbound = leg(destination, origin, BACK_DATE, back, home)
        useful = (
            datetime.fromisoformat(inbound["segments"][0]["departure"])
            - datetime.fromisoformat(outbound["segments"][0]["arrival"])
        )
        trips.append(
            {
                "id": key,
                "price": price,
                "outbound": outbound,
                "inbound": inbound,
                "useful_minutes": int(useful.total_seconds() // 60),
                "needs_recheck": True,
                "destination_airport_change": False,
            }
        )
    return trips


@app.get("/")
def demo():
    token = i18n.set_language("en")
    try:
        try:
            filters = ResultFilters.parse(request.args)
        except SearchValidationError as exc:
            return i18n.translate(str(exc), "en"), 400
        sort = request.args.get("sort", "price")
        if sort not in SORTS:
            sort = "price"
        result = browse_results(sample_trips(), sort=sort, filters=filters)
        return render_template(
            "portfolio_demo.html",
            result=result,
            sort=sort,
            sorts=SORTS,
            args=request.args,
        )
    finally:
        i18n.reset(token)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5050, debug=False)
