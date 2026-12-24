"""HTTP interface for planning, progress, cancellation and fresh rechecks."""

from __future__ import annotations

import json

from flask import Blueprint, Response, jsonify, redirect, render_template, request

from . import airports, i18n, routes
from .flexible import FlexibleRequest, SearchValidationError, build_plan, integer
from .flexible_jobs import JobManager
from .live_quotes import LiveUnavailable, seconds_per_search
from .pdf_export import MAX_PER_CITY, PER_CITY, build_pdf
from .result_browser import ResultFilters

blueprint = Blueprint("flexible", __name__)
manager = JobManager()


def plan_request():
    spec = FlexibleRequest.parse(request.get_json(silent=True))
    route_map = candidate_routes(spec)
    plan = build_plan(spec, route_map)
    return spec, plan


def candidate_routes(spec):
    if spec.destinations:
        return {}
    if spec.destination_set != "real":
        return {origin: airports.destination_set(spec.destination_set) for origin in spec.origins}
    route_map = {origin: routes.destinations(origin) for origin in spec.origins}
    if not all(route_map.values()):
        # Seed pool for origins without a route catalog: every candidate needs
        # a live search; this does not imply a connection from that origin.
        snapshot = json.loads(routes.SNAPSHOT.read_text())
        route_map["catalogo_generale"] = sorted(
            {code for codes in snapshot.values() if isinstance(codes, list) for code in codes}
        )
    return route_map


@blueprint.route("/")
def page():
    return render_template("weekends.html", destination_sets=airports.DESTINATION_SETS)


@blueprint.route("/weekends")
@blueprint.route("/classic")
def old_page():
    return redirect("/", code=302)


@blueprint.errorhandler(SearchValidationError)
def invalid(exc):
    return jsonify(error=i18n.translate(str(exc))), 400


@blueprint.errorhandler(KeyError)
def missing(_exc):
    return jsonify(error=i18n.translate("Ricerca o risultato non trovato.")), 404


def localized_plan(plan):
    """Plan without its tasks, with the engine's notes in the page language."""
    visible = {k: v for k, v in plan.items() if k != "tasks"}
    for key, value in visible.items():
        if isinstance(value, str):
            visible[key] = i18n.translate(value)
        elif isinstance(value, list) and all(isinstance(item, str) for item in value):
            visible[key] = [i18n.translate(item) for item in value]
    return visible


@blueprint.route("/api/flexible/plan", methods=["POST"])
@blueprint.route("/api/search/plan", methods=["POST"])
def preview():
    spec, plan = plan_request()
    visible = localized_plan(plan)
    seconds = plan["searches_upper_bound"] * seconds_per_search(spec)
    visible["estimated_minutes"] = round(seconds / 60, 1)
    return jsonify(request=spec.to_dict(), plan=visible)


@blueprint.route("/api/flexible/jobs", methods=["POST"])
@blueprint.route("/api/search/jobs", methods=["POST"])
def create():
    spec, plan = plan_request()
    try:
        job_id = manager.create(spec, plan)
    except ValueError as exc:
        return jsonify(error=i18n.translate(str(exc))), 409
    return jsonify(id=job_id), 202


@blueprint.route("/api/flexible/jobs/<job_id>")
@blueprint.route("/api/search/jobs/<job_id>")
def status(job_id):
    offset = integer(request.args.get("offset", 0), "pagina", 0, 10000000)
    job = manager.public(
        job_id,
        request.args.get("sort", "price"),
        offset,
        ResultFilters.parse(request.args),
        request.args.get("focus", ""),
    )
    # Messages are saved in Italian, also by searches started from the English page.
    job["issues"] = [i18n.translate(issue) for issue in job.get("issues", [])]
    job["current"] = i18n.translate(job.get("current"))
    job["plan"] = localized_plan(job["plan"])
    return jsonify(job)


@blueprint.route("/api/search/jobs/<job_id>/export.pdf")
def export_pdf(job_id):
    """The saved results under the current filters, as an easy-to-share PDF."""
    per_city = integer(
        request.args.get("per_city", PER_CITY), "Voli per destinazione", 1, MAX_PER_CITY
    )
    spec, trips = manager.export(job_id, ResultFilters.parse(request.args))
    filename = i18n.tr("voli-weekend.pdf", "weekend-flights.pdf")
    return Response(
        build_pdf(spec, trips, per_city),
        mimetype="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@blueprint.route("/api/flexible/jobs/<job_id>/cancel", methods=["POST"])
@blueprint.route("/api/search/jobs/<job_id>/cancel", methods=["POST"])
def cancel(job_id):
    manager.cancel(job_id)
    return jsonify(success=True)


@blueprint.route("/api/flexible/jobs/<job_id>/resume", methods=["POST"])
@blueprint.route("/api/search/jobs/<job_id>/resume", methods=["POST"])
def resume(job_id):
    try:
        manager.resume(job_id)
    except ValueError as exc:
        return jsonify(error=i18n.translate(str(exc))), 409
    return jsonify(success=True), 202


@blueprint.route("/api/flexible/jobs/<job_id>/results/<result_id>/recheck", methods=["POST"])
@blueprint.route("/api/search/jobs/<job_id>/results/<result_id>/recheck", methods=["POST"])
def recheck(job_id, result_id):
    try:
        check = dict(manager.recheck(job_id, result_id))
    except LiveUnavailable as exc:
        return jsonify(error=i18n.translate(str(exc)), status="unavailable"), 503
    if "message" in check:
        check["message"] = i18n.translate(check["message"])
    return jsonify(check)


@blueprint.route(
    "/api/search/jobs/<job_id>/results/<result_id>/price-insights/legs", methods=["POST"]
)
def leg_insights(job_id, result_id):
    """Google's price insights for the outbound and the return of a trip, on request."""
    try:
        return jsonify(manager.leg_insights(job_id, result_id))
    except LiveUnavailable as exc:
        return jsonify(error=i18n.translate(str(exc)), status="unavailable"), 503
