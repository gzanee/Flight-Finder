"""Resumable local search jobs. Persist progress; stop on blocks, never invent no availability."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from . import price_insights as insights
from .airports import details as airport_details
from .flexible import (
    FlexibleRequest,
    combine,
    fingerprint,
    matches,
    return_routes,
    search_passes,
    single_trip,
)
from .live_quotes import (
    QUOTE_TTL,
    LiveBlocked,
    LiveMissingData,
    LiveQuotes,
    LiveTransient,
    LiveUnavailable,
    round_trip_url,
    seconds_per_search,
)
from .result_browser import ResultFilters, browse_results, sort_key

logger = logging.getLogger(__name__)

# Jobs saved by an engine with another cursor search again, keeping their trips.
ENGINE = 3
# A job with thousands of trips is several MB: write it at most this often.
# The last second of work is repeated after a crash, never lost or invented.
SAVE_INTERVAL = 1.0
# Requests of this run to observe before trusting their measured pace.
PACE_SAMPLE = 3
# After the search, trips are compared with Google's single-ticket return
# fares: one request per route and pair of dates, at most this many.
ROUND_TRIP_CHECKS = 150
# After the search, Google's price insights (low / typical / high for the
# route and dates): one request per trip key, the cheapest trips of each
# destination first, at most this many. Asked before the comparison above.
# Measured 2026-12-16 (VCE+TSF, January, everywhere): 147 keys hold the cheapest
# price of the 116 destinations; 100 left out ties such as Napoli's second 30 €.
PRICE_INSIGHT_CHECKS = 150
SHOWN_AIRPORTS = 3
# Fields the API writes while the worker runs: the worker reloads them before saving.
API_FIELDS = ("rechecks", "leg_insights")
# Threads per Google slot. A request waiting to retry after Google's temporary
# error holds a thread, not a slot: the other threads keep the slots busy.
THREADS_PER_SLOT = 3
# A request Google kept failing (5 retries of its error over about a minute, or
# a page without data twice) is asked again after these pauses, with the same
# attempts, while the rest of its stage goes on; then the search stops as
# before. Measured 2026-12-16: Google's failures come in windows of 10-15
# minutes and stick to a request, so a later turn often succeeds.
DEFERRED_PAUSES = (30, 60)
DEFERRED = (LiveTransient, LiveMissingData)


class Ahead:
    """Fetch items in parallel, hand them back in order.

    Iterating yields (item, get): `get()` returns the item's result, fetched
    up to `workers` requests ahead. Results are used in order, so the saved
    cursor counts only the requests whose results were kept: whatever was
    fetched past it is searched again on resume. Leaving the block cancels
    what has not started and waits for the requests in flight. With one
    worker every item is fetched only when its turn comes, as before.
    """

    def __init__(self, items, fetch, workers, running=lambda: True):
        self.items, self.fetch, self.workers = list(items), fetch, workers
        self.running = running  # False once the search is stopped: no more retries
        self.pool = ThreadPoolExecutor(workers) if workers > 1 and len(self.items) > 1 else None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self.pool:
            self.pool.shutdown(wait=True, cancel_futures=True)

    def __iter__(self):
        if self.pool is None:
            for item in self.items:
                yield item, lambda item=item: self._later(item, lambda item=item: self.fetch(item))
            return
        for item, first in self.first_attempts():
            yield item, lambda item=item, first=first: self._later(item, first)

    def first_attempts(self):
        """Refill a slot only after the consumer has processed one result."""
        if self.pool is None:
            for item in self.items:
                yield item, lambda item=item: self.fetch(item)
            return
        items = iter(self.items)
        pending = deque()
        while True:
            while len(pending) < self.workers:
                try:
                    item = next(items)
                except StopIteration:
                    break
                pending.append((item, self.pool.submit(self.fetch, item)))
            if not pending:
                return
            item, future = pending.popleft()
            yield item, future.result

    def recover(self, item, error):
        def failed():
            raise error

        return self._later(item, failed)

    def _later(self, item, first):
        """The item's result; if Google kept failing it, ask again after a pause.

        The requests after it keep running meanwhile, so one stubborn page
        does not hold the others back, and they are used in order.
        """
        try:
            return first()
        except DEFERRED as exc:
            error = exc
        for pause in DEFERRED_PAUSES:
            logger.info("Google kept failing %s; asking again in %d s", item, pause)
            deadline = time.monotonic() + pause
            while time.monotonic() < deadline:
                if not self.running():
                    raise error
                time.sleep(max(0.0, min(1.0, deadline - time.monotonic())))
            try:
                return self.fetch(item)
            except DEFERRED as exc:
                error = exc
        raise error


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def airport_list(codes):
    if len(codes) <= SHOWN_AIRPORTS:
        return ", ".join(codes)
    return f"{', '.join(codes[: SHOWN_AIRPORTS - 1])} e altri {len(codes) - SHOWN_AIRPORTS + 1}"


def result_airports(job):
    codes = set(job["request"]["origins"])
    for trip in job["results"]:
        for leg in (trip["outbound"], trip["inbound"]):
            if leg:
                for segment in leg["segments"]:
                    codes.update((segment["from_code"], segment["to_code"]))
    return {code: airport_details(code) for code in sorted(codes)}


class JobManager:
    _prefetch = None  # pages fetched ahead of their turn, only while a search runs

    def __init__(self, path=None, live=None):
        self.path = Path(
            path or Path(os.getenv("FLIGHT_FINDER_CACHE_DIR", ".cache")) / "weekends.sqlite3"
        )
        self.live = live or LiveQuotes(cache_path=self.path.with_suffix(".quotes.sqlite3"))
        self._lock = threading.Lock()
        self._worker = None
        self._active_job_id = None
        self._ready = False
        self._saved_at = 0.0
        self._save_cost = 0.0

    def connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=15)
        if not self._ready:
            db.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
            db.commit()
            self._ready = True
        return db

    def save(self, job):
        db = self.connection()
        try:
            db.execute("INSERT OR REPLACE INTO jobs VALUES (?, ?)", (job["id"], json.dumps(job)))
            db.commit()
        finally:
            db.close()

    def stored(self, job_id, *fields):
        """Single fields of a saved job, without decoding its results."""
        db = self.connection()
        try:
            columns = ", ".join("json_extract(body, ?)" for _ in fields)
            row = db.execute(
                f"SELECT {columns} FROM jobs WHERE id = ?",
                (*("$." + field for field in fields), job_id),
            ).fetchone()
        finally:
            db.close()
        if not row:
            raise KeyError(job_id)
        return row

    def get(self, job_id):
        db = self.connection()
        try:
            row = db.execute("SELECT body FROM jobs WHERE id = ?", (job_id,)).fetchone()
        finally:
            db.close()
        if not row:
            raise KeyError(job_id)
        return json.loads(row[0])

    def create(self, request, plan):
        with self._lock:
            if self._worker and self._worker.is_alive():
                raise ValueError("Una ricerca è già in corso: fermala prima di avviarne un altra.")
            job = {
                "id": uuid.uuid4().hex,
                "request": asdict(request),
                "plan": plan,
                "status": "running",
                "engine": ENGINE,
                "completed": 0,
                "total": plan["searches_upper_bound"],
                "cursor": [0, 0, 0],
                "pass": 0,
                "outbound": {},
                "requests": 0,
                "return_days": 0,
                "return_requests": 0,
                "eta_seconds": None,
                "results": {},
                "rechecks": {},
                "unverified": 0,
                "empty_searches": 0,
                "issues": [],
                "created_at": utc_now(),
                "updated_at": utc_now(),
                "current": None,
            }
            self.save(job)
            self._launch(job["id"])
        return job["id"]

    def _launch(self, job_id):
        self._active_job_id = job_id
        self._worker = threading.Thread(target=self.run, args=(job_id,), daemon=True)
        self._worker.start()

    def resume(self, job_id):
        with self._lock:
            if self._worker and self._worker.is_alive():
                raise ValueError("Attendi che la ricerca attiva si fermi.")
            job = self.get(job_id)
            if job["status"] == "complete":
                raise ValueError("Ricerca già completata. Avviane una nuova per prezzi aggiornati.")
            job["status"] = "running"
            job["issues"] = []
            self.save(job)
            self._launch(job_id)

    def cancel(self, job_id):
        with self._lock:
            job = self.get(job_id)
            if job["status"] == "running":
                job["status"] = "cancelling"
                self.save(job)

    def stopped(self, job_id):
        return self.stored(job_id, "status")[0] == "cancelling"

    def run(self, job_id):
        """One bulk Google job per cache directory, even with separate job databases."""
        if not isinstance(self.live, LiveQuotes):
            return self._run(job_id)
        root = Path(os.getenv("FLIGHT_FINDER_CACHE_DIR", ".cache"))
        lease = None
        try:
            try:
                root.mkdir(parents=True, exist_ok=True)
                lease = sqlite3.connect(root / "google-worker.sqlite3", timeout=0)
                lease.execute("BEGIN IMMEDIATE")
            except (OSError, sqlite3.Error) as exc:
                busy = getattr(exc, "sqlite_errorcode", None) in (
                    getattr(sqlite3, "SQLITE_BUSY", 5),
                    getattr(sqlite3, "SQLITE_LOCKED", 6),
                ) or "locked" in str(exc)
                message = (
                    "Un'altra ricerca sta già usando Google Flights. Riprova quando termina."
                    if busy
                    else "Impossibile aprire la cache locale delle ricerche."
                )
                with self._lock:
                    job = self.get(job_id)
                    job.update(status="interrupted", issues=[message])
                    self.save(job)
                return None
            return self._run(job_id)
        finally:
            if lease is not None:
                lease.close()

    def _run(self, job_id):
        job = self.get(job_id)
        request = FlexibleRequest(**job["request"])
        passes = search_passes(request, job["plan"]["destinations"])
        if job.get("engine") != ENGINE:
            job.update(
                engine=ENGINE, completed=0, cursor=[0, 0, 0], outbound={}, requests=0, stage_kept=[]
            )
            job.update({"pass": 0, "return_days": 0, "return_requests": 0})
        job["total"] = sum(schedule.total for schedule in passes)
        self._saved_at = 0.0
        self._save_cost = 0.0
        pace = {"started": time.monotonic(), "requests": 0}
        self._start_metrics(job)
        slots = getattr(self.live, "concurrency", 1)
        self._prefetch = (
            ThreadPoolExecutor(slots)
            if slots > 1 and getattr(self.live, "shares_results", False)
            else None
        )
        try:
            status = "complete"
            for number in range(job["pass"], len(passes)):
                pace["later"] = sum(
                    p.total * seconds_per_search(p.request) for p in passes[number + 1 :]
                )
                pace["done"] = sum(p.total for p in passes[:number])
                pace["label"] = (
                    ("Voli diretti · ", "Con scalo · ")[number] if len(passes) > 1 else ""
                )
                if self._search(job, request, passes[number], pace) == "cancelled":
                    status = "cancelled"
                    break
                job.update({"pass": number + 1, "cursor": [0, 0, 0], "outbound": {}})
                job.update(return_days=0, return_requests=0)
            self._phase(job, "search")
            if status == "complete" and not self._finish_fares(job, request):
                status = "cancelled"
            job["status"] = status
            if status == "complete" and passes[-1].unsold_from:
                job["issues"] = [
                    f"Google vende i voli fino al {'/'.join(passes[-1].horizon.split('-')[::-1])}: "
                    "le date successive non sono state cercate."
                ]
        except LiveBlocked as exc:
            job["status"] = "blocked"
            job["issues"] = [str(exc)]
        except Exception as exc:
            job["status"] = "interrupted"
            job["issues"] = [
                str(exc)
                if isinstance(exc, LiveUnavailable)
                else "Ricerca interrotta da un errore; il progresso è salvato."
            ]
        finally:
            if self._prefetch is not None:
                self._prefetch.shutdown(wait=True, cancel_futures=True)
                self._prefetch = None
            self._update_metrics(job)
            job["updated_at"] = utc_now()
            if job["status"] == "complete":
                job["eta_seconds"] = 0
            with self._lock:
                if self.stored(job_id, "status")[0] == "cancelling":
                    job["status"] = "cancelled"
                self._reload_api_fields(job)
                self.save(job)

    def _stage(self, job, batches, fetch, label, keep, index, stage, batch, schedule, pace):
        """Keep valid batches beyond a gap. Never cross a stage with missing data."""
        saved = set(job.get("stage_kept", []))
        todo = [n for n in range(batch, len(batches)) if n not in saved]
        pending = []
        cursor = batch

        def commit(n, result):
            nonlocal cursor
            saved.add(n)
            while cursor in saved:
                saved.remove(cursor)
                cursor += 1
            keep(result, cursor + len(saved))
            job["stage_kept"] = sorted(saved)
            job["cursor"] = [index, stage, cursor]
            self._advance(job, schedule, pace)

        def ask(n):
            return fetch(batches[n])

        with Ahead(todo, ask, self._workers(), self._running(job)) as ahead:
            for n, get in ahead.first_attempts():
                if not self._begin(job, label(batches[n])):
                    return False
                try:
                    result = get()
                except DEFERRED as exc:
                    pending.append((n, exc))
                    # An outage should not fan out across the entire schedule.
                    if len(pending) >= self._workers():
                        first, error = pending.pop(0)
                        if not self._begin(job, label(batches[first])):
                            return False
                        commit(first, ahead.recover(first, error))
                else:
                    commit(n, result)
            for n, error in pending:
                if not self._begin(job, label(batches[n])):
                    return False
                commit(n, ahead.recover(n, error))
        job.pop("stage_kept", None)
        return True

    def _search(self, job, request, schedule, pace):
        """Run one schedule from the saved cursor; return the final status.

        The cursor is (day, stage, batch): stage 0 prices the outbound legs of
        the day, stage 1 the returns its earlier outbounds made worth pricing.
        The cursor points at the first gap. stage_kept records later successful batches.
        Searches use the schedule's request; offers are judged by the user's.
        """
        start, stage, batch = job["cursor"]
        searched, done, prefix = schedule.request, pace["done"], pace["label"]
        prefetched = set()
        for index in range(start, len(schedule.days)):
            day = schedule.days[index]
            base = done + schedule.units_before(index)
            following = next(
                (d for d in schedule.days[index + 1 :] if d in schedule.out_days), None
            )
            if following and following not in prefetched:
                prefetched.add(following)  # its outbounds are known: start them early
                for origins, destinations in schedule.out_batches[: self._workers()]:
                    self._ahead_of_time("prefetch_many", origins, destinations, following, searched)
            outs = len(schedule.out_batches) if day in schedule.out_days else 0
            if stage == 0:

                def out(b, day=day):
                    return self.live.search_many(*b, day, searched)

                def out_label(pair, day=day):
                    return f"{prefix}{airport_list(pair[0])} → {airport_list(pair[1])} · {day}"

                def keep_out(found, count, day=day, base=base):
                    self._keep_outbound(job, request, day, found)
                    job["completed"] = base + count

                if not self._stage(
                    job,
                    schedule.out_batches[:outs],
                    out,
                    out_label,
                    keep_out,
                    index,
                    0,
                    batch,
                    schedule,
                    pace,
                ):
                    return "cancelled"
                stage, batch = 1, 0
            if day in schedule.outs_for:
                wanted = self._wanted_returns(job, request, schedule, day)
                batches = schedule.return_batches(wanted)

                def back(b, day=day):
                    return self.live.search_many(*b, day, searched, inbound=True)

                def back_label(pair, day=day):
                    route = f"{airport_list(pair[0])} → {airport_list(pair[1])}"
                    return f"{prefix}Ritorno: {route} · {day}"

                def keep_back(found, count, day=day, wanted=wanted, start_at=base + outs):
                    self._combine_returns(job, request, day, found, wanted)
                    job["completed"] = start_at + min(count, schedule.back_bound)
                    job["return_requests"] += 1

                if not self._stage(
                    job, batches, back, back_label, keep_back, index, 1, batch, schedule, pace
                ):
                    return "cancelled"
                job["return_days"] += 1
            for key in [k for k in job["outbound"] if schedule.last_back.get(k[-10:], "") <= day]:
                del job["outbound"][key]  # every return day of that outbound has been priced
            stage, batch = 0, 0
            job["cursor"] = [index + 1, 0, 0]
            job["completed"] = done + schedule.units_before(index + 1)
        return "complete"

    @staticmethod
    def _round_trip_key(trip):
        """Route and dates of a trip that one return ticket could cover, else None."""
        out, back = trip["outbound"]["segments"], (trip.get("inbound") or {}).get("segments")
        if not back:
            return None
        origin, destination = out[0]["from_code"], out[-1]["to_code"]
        if (back[0]["from_code"], back[-1]["to_code"]) != (destination, origin):
            return None
        return f"{origin}|{destination}|{out[0]['departure'][:10]}|{back[0]['departure'][:10]}"

    @staticmethod
    def _by_route_then_price(job, key_of):
        """Trip keys, cheapest first, in this order:

        1. the cheapest trip of every destination;
        2. its other dates and origins at that same price (a destination is
           shown with all of them);
        3. the cheapest dates of every route not asked yet;
        4. the rest by price.
        """
        price = {}
        for trip in job["results"].values():
            key = key_of(trip)
            if key:
                price[key] = min(trip["price"], price.get(key, trip["price"]))
        by_price = sorted(price, key=lambda key: (price[key], key))
        first, cheapest = {}, {}
        for key in by_price:
            destination = key.split("|")[1]  # "VCE|BCN|...": BCN
            first.setdefault(destination, key)
            cheapest.setdefault(destination, price[key])
        order = list(first.values())
        order += [
            key
            for key in by_price
            if price[key] == cheapest[key.split("|")[1]] and key not in order
        ]
        chosen, routes = set(order), {key[:7] for key in order}  # "VCE|BCN"
        for key in by_price:
            if key not in chosen and key[:7] not in routes:
                order.append(key)
                chosen.add(key)
                routes.add(key[:7])
        return order + [key for key in by_price if key not in chosen]

    @staticmethod
    def _insight_legs(trip):
        """(key, legs) of the one Google search that prices this whole trip, else None.

        A return trip needs the same airports both ways (one return ticket);
        a one-way trip is its single flight.
        """
        out = trip["outbound"]["segments"]
        origin, destination = out[0]["from_code"], out[-1]["to_code"]
        day = out[0]["departure"][:10]
        if not trip.get("inbound"):
            return f"{origin}|{destination}|{day}", [(origin, destination, day)]
        key = JobManager._round_trip_key(trip)
        if key is None:
            return None
        back = key.split("|")[3]
        return key, [(origin, destination, day), (destination, origin, back)]

    def _finish_fares(self, job, request):
        """Publish fares before waiting for optional price history.

        Prepare a bounded window of history lookups alongside the return fare
        comparison. Only the job thread edits the job and writes checkpoints.
        """
        early = {}
        if self.stopped(job["id"]):
            return False
        if request.baggage == "base" and self._prefetch is not None:
            legs_of, keys = self._insight_plan(job)
            for key in keys[: self._workers()]:
                early[key] = self._prefetch.submit(self.live.price_insights, legs_of[key], request)
        if not self._compare_round_trips(job, request):
            return False
        self._phase(job, "round_trips")
        if job["results"]:
            self._saved_at = 0.0
            self._progress(job)
        if not self._fetch_price_insights(job, request, early):
            return False
        return self._phase(job, "price_insights")

    def _insight_plan(self, job):
        records = job.get("price_insights", {})
        legs_of = {}
        for trip in job["results"].values():
            found = self._insight_legs(trip)
            if found:
                legs_of[found[0]] = found[1]
        ordered = self._by_route_then_price(
            job, lambda trip: (self._insight_legs(trip) or (None,))[0]
        )
        return legs_of, [key for key in ordered[:PRICE_INSIGHT_CHECKS] if key not in records]

    def _fetch_price_insights(self, job, request, early=None):
        """Only wait for historical data after the bookable fares are visible."""
        if request.baggage != "base":
            return True
        records = job.setdefault("price_insights", {})
        legs_of, keys = self._insight_plan(job)
        base = job["completed"]
        job["total"] = base + len(keys)

        def fetch(key):
            if early and key in early:
                return early[key].result()
            return self.live.price_insights(legs_of[key], request)

        with Ahead(keys, fetch, self._workers(), self._running(job)) as ahead:
            for number, (key, get) in enumerate(ahead):
                legs = legs_of[key]
                label = f"Andamento prezzi Google: {legs[0][0]} → {legs[0][1]} · {legs[0][2]}"
                if not self._begin(job, label):
                    return False
                record = get()
                if record is not None:
                    records[key] = record
                job["completed"] = base + number + 1
                job["eta_seconds"] = round((len(keys) - number - 1) * seconds_per_search(request))
                self._progress(job)
        return True

    def _compare_round_trips(self, job, request):
        """Compare trips with Google's single-ticket return fares; False if stopped.

        One request covers a route on a pair of dates. The cheapest dates of
        every route come first, then the other dates by price, up to the cap.
        """
        ordered = self._by_route_then_price(job, self._round_trip_key)
        fares = job.setdefault("round_trips", {})
        keys = [key for key in ordered[:ROUND_TRIP_CHECKS] if key not in fares]
        base = job["completed"]
        job["total"] = base + len(keys)
        fetch = lambda key: self.live.round_trip(*key.split("|"), request)  # noqa: E731
        with Ahead(keys, fetch, self._workers(), self._running(job)) as ahead:
            for number, (key, get) in enumerate(ahead):
                origin, destination, out, _back = key.split("|")
                label = f"Confronto con biglietto A/R: {origin} → {destination} · {out}"
                if not self._begin(job, label):
                    return False
                found = get()
                if found is not None:
                    fares[key] = found
                job["completed"] = base + number + 1
                job["eta_seconds"] = round((len(keys) - number - 1) * seconds_per_search(request))
                self._progress(job)
        return True

    def _running(self, job):
        return lambda: not self.stopped(job["id"])

    def _workers(self):
        slots = getattr(self.live, "concurrency", 1)
        return slots * THREADS_PER_SLOT if slots > 1 else 1

    def _ahead_of_time(self, method, *args):
        """Fetch a page the search will need soon, if the client shares results.

        Only a client that answers identical requests once (`shares_results`)
        gets them: the page is then used, not asked again, when its turn comes.
        """
        if self._prefetch is not None:
            self._prefetch.submit(getattr(self.live, method), *args)

    def _start_metrics(self, job):
        """Measure this run: wall time, phases, first result and Google requests."""
        self._run_started = self._phase_started = time.monotonic()
        self._stats_before = dict(getattr(self.live, "stats", {}))
        job["metrics"] = {
            "started_at": utc_now(),
            "seconds": 0.0,
            "first_result_seconds": 0.0 if job["results"] else None,
            "phases": {},
            "requests": {},
        }

    def _phase(self, job, name):
        now = time.monotonic()
        job["metrics"]["phases"][name] = round(now - self._phase_started, 1)
        self._phase_started = now
        return True

    def _update_metrics(self, job):
        metrics = job.get("metrics")
        if metrics is None or not hasattr(self, "_run_started"):
            return
        metrics["seconds"] = round(time.monotonic() - self._run_started, 1)
        if metrics["first_result_seconds"] is None and job["results"]:
            metrics["first_result_seconds"] = metrics["seconds"]
        stats = getattr(self.live, "stats", {})
        metrics["requests"] = {
            # Counters since this run started; the lowest adaptive rate as it is.
            name: value if name == "lowest_rate" else value - self._stats_before.get(name, 0)
            for name, value in stats.items()
        }

    def _begin(self, job, label):
        if self.stopped(job["id"]):
            return False
        job["current"] = label
        self._progress(job)
        return True

    def _advance(self, job, schedule, pace):
        job["requests"] += 1
        pace["requests"] += 1
        measured = (time.monotonic() - pace["started"]) / pace["requests"]
        default = seconds_per_search(schedule.request)
        seconds = measured if pace["requests"] >= PACE_SAMPLE else default
        share = (
            job["return_requests"] / (job["return_days"] * schedule.back_bound)
            if job["return_days"] and schedule.back_bound
            else 1
        )
        remaining = schedule.remaining(job["cursor"], share) - len(job.get("stage_kept", []))
        left = max(0, remaining) * seconds + pace["later"]
        job["eta_seconds"] = round(left)
        self._progress(job)

    def _keep_outbound(self, job, request, day, found):
        for (origin, destination), result in found.items():
            job["unverified"] += result["unverified"]
            job["empty_searches"] += int(result["empty"])
            outbound = [
                q
                for q in result["quotes"]
                if matches(q, request, origin, destination, day) and q["price"] <= request.budget
            ]
            if request.trip_type == "one_way":
                for quote in outbound:
                    trip = single_trip(quote, request)
                    job["results"][trip["id"]] = trip
            elif outbound:
                job["outbound"][f"{origin}|{destination}|{day}"] = outbound

    @staticmethod
    def _wanted_returns(job, request, schedule, day):
        """Return routes worth pricing on `day`, each with the outbounds it completes."""
        wanted = {}
        for out in schedule.outs_for[day]:
            for origin, destination in schedule.routes:
                outbound = job["outbound"].get(f"{origin}|{destination}|{out}")
                if outbound:
                    for route in return_routes(request, origin, destination):
                        wanted.setdefault(route, []).extend(outbound)
        return wanted

    @staticmethod
    def _combine_returns(job, request, day, found, wanted):
        for (away, home), result in found.items():
            job["unverified"] += result["unverified"]
            job["empty_searches"] += int(result["empty"])
            inbound = [
                q for q in result["quotes"] if matches(q, request, away, home, day, inbound=True)
            ]
            for a in wanted.get((away, home), ()):
                for b in inbound:
                    pair = combine(a, b, request)
                    if pair:
                        job["results"][pair["id"]] = pair

    def _progress(self, job):
        self._update_metrics(job)
        # A job of tens of MB takes seconds to write: never spend more than
        # about a fifth of the time saving.
        if time.monotonic() - self._saved_at < max(SAVE_INTERVAL, 5 * self._save_cost):
            return
        started = time.monotonic()
        job["updated_at"] = utc_now()
        with self._lock:
            if self.stored(job["id"], "status")[0] == "cancelling":
                return
            self._reload_api_fields(job)
            self.save(job)
        self._saved_at = time.monotonic()
        self._save_cost = self._saved_at - started

    def _reload_api_fields(self, job):
        """Keep what the API saved meanwhile (rechecks, leg insights); call under the lock."""
        for field, value in zip(API_FIELDS, self.stored(job["id"], *API_FIELDS), strict=True):
            job[field] = json.loads(value or "{}")

    def public(self, job_id, sort="price", offset=0, filters=None, focus=""):
        job = self.get(job_id)
        if job["status"] in ("running", "cancelling") and not (
            self._active_job_id == job_id and self._worker and self._worker.is_alive()
        ):
            job["status"] = "interrupted"
            job["issues"] = ["Server riavviato: premi Riprendi per continuare."]
        all_results = self._current_results(job)
        job["airports"] = result_airports({**job, "results": all_results})
        job.update(browse_results(all_results, sort, offset, filters, focus))
        request = FlexibleRequest(**job["request"])
        records = job.get("price_insights", {})
        for item in job["results"]:  # only the visible page
            item["round_trip_url"] = round_trip_url(item, request)
            # The history is long: only the trips on screen carry it.
            insight = item["price_insight"]
            if "google" in insight or insight["status"] == "available":
                key = self._insight_legs(item)[0]
                insight["history"] = records[key]["insight"]["history"]
        job["plan"] = {k: v for k, v in job["plan"].items() if k != "tasks"}
        for internal in ("outbound", "cursor", "round_trips", "price_insights", "leg_insights"):
            job.pop(internal, None)
        return job

    @staticmethod
    def _current_results(job):
        """Saved trips with rechecks applied; removes results/rechecks from job."""
        results = job.pop("results")
        for result_id, check in job.pop("rechecks", {}).items():
            if check["status"] == "confirmed":
                results[result_id] = check["result"]
            else:
                results.pop(result_id, None)
        all_results = list(results.values())
        now = datetime.now(timezone.utc)
        fares = job.get("round_trips", {})
        for item in all_results:
            age = (now - datetime.fromisoformat(item["checked_at"])).total_seconds()
            item["needs_recheck"] = age > QUOTE_TTL
            # A cheaper single return ticket with this outbound is only a hint:
            # Google does not name the return it implies, so it may not be the
            # one of this trip. The price stays the one of these two flights.
            fare = fares.get(JobManager._round_trip_key(item) or "", {}).get(item["id"][:24])
            if fare and fare < item["price"]:
                item["round_trip_from"] = fare
            item["price_insight"] = JobManager._trip_insight(job, item)
        return all_results

    @staticmethod
    def _trip_insight(job, trip):
        """Google's verdict on this trip's price, or why there is none. Never estimated."""
        found = JobManager._insight_legs(trip)
        if found is None:
            return {"status": "unavailable", "reason": insights.ROUTE}
        if job["request"].get("baggage", "base") != "base":
            return {"status": "unavailable", "reason": insights.BAGGAGE}
        record = job.get("price_insights", {}).get(found[0])
        if record is None:
            running = job["status"] in ("running", "cancelling")
            return {
                "status": "unavailable",
                "reason": insights.PENDING if running else insights.NOT_CHECKED,
            }
        # Google keys a return ticket by its outbound, a one-way search by its flight.
        return insights.judge(record, trip["price"], [trip["id"][:24]])

    def export(self, job_id, filters=None):
        """Request and filtered trips for a PDF, cheapest first. No provider calls."""
        job = self.get(job_id)
        filters = filters or ResultFilters()
        trips = sorted(
            (t for t in self._current_results(job) if filters.matches(t)),
            key=lambda t: sort_key(t, "price"),
        )
        return job["request"], trips

    def recheck(self, job_id, result_id):
        job = self.get(job_id)
        pair = job["results"][result_id]
        previous_check = job.get("rechecks", {}).get(result_id)
        if previous_check and previous_check["status"] == "confirmed":
            pair = previous_check["result"]
        request = FlexibleRequest(**job["request"])
        selected = []
        for key in ("outbound", "inbound"):
            quote = pair[key]
            if quote is None:
                continue
            origin = quote["segments"][0]["from_code"]
            destination = quote["segments"][-1]["to_code"]
            day = quote["segments"][0]["departure"][:10]
            result = self.live.search(
                origin, destination, day, request, inbound=key == "inbound", fresh=True
            )
            match = next(
                (
                    q
                    for q in result["quotes"]
                    if fingerprint(q) == fingerprint(quote)
                    and matches(q, request, origin, destination, day, key == "inbound")
                ),
                None,
            )
            if match is None:
                return self._store_recheck(
                    job_id,
                    result_id,
                    {
                        "status": "not_confirmed",
                        "message": "Gli stessi voli non sono stati confermati con questi filtri. "
                        "Il risultato precedente non è più valido.",
                    },
                )
            selected.append(match)
        updated = (
            single_trip(selected[0], request)
            if request.trip_type == "one_way"
            else combine(*selected, request)
        )
        if updated is None:
            return self._store_recheck(
                job_id,
                result_id,
                {
                    "status": "outside_filters",
                    "message": "Il prezzo o gli orari non rispettano più i filtri.",
                },
            )
        return self._store_recheck(
            job_id,
            result_id,
            {
                "status": "confirmed",
                "result": updated,
                "price_changed": updated["price"] != pair["price"],
            },
        )

    def leg_insights(self, job_id, result_id):
        """Google's verdict on each flight of a trip, asked on request and kept in the job.

        Each leg is a one-way search without filters: the verdict holds only if
        Google lists this flight at this price and that is its current price.
        """
        job = self.get(job_id)
        trip = job["results"][result_id]
        check = job.get("rechecks", {}).get(result_id)
        if check and check["status"] == "confirmed":
            trip = check["result"]
        request = FlexibleRequest(**job["request"])
        saved = job.get("leg_insights", {})
        found, output = {}, {}
        for side in ("outbound", "inbound"):
            quote = trip[side]
            if quote is None:
                continue
            if request.baggage != "base":
                output[side] = {"status": "unavailable", "reason": insights.BAGGAGE}
                continue
            first = quote["segments"][0]
            legs = [(first["from_code"], quote["segments"][-1]["to_code"], first["departure"][:10])]
            key = "|".join(legs[0])
            record = saved.get(key) or self.live.price_insights(legs, request)
            if record is None:
                output[side] = {"status": "unavailable", "reason": insights.NOT_CHECKED}
                continue
            found[key] = record
            output[side] = insights.judge(record, quote["price"], [fingerprint(quote)])
            if record.get("insight"):
                output[side]["history"] = record["insight"]["history"]
        if found:
            with self._lock:
                job = self.get(job_id)
                job.setdefault("leg_insights", {}).update(found)
                self.save(job)
        return output

    def _store_recheck(self, job_id, result_id, check):
        with self._lock:
            job = self.get(job_id)
            job.setdefault("rechecks", {})[result_id] = check
            job["updated_at"] = utc_now()
            self.save(job)
        return check
