from flightcore import airports, routes
from flightcore.flexible import Schedule, build_plan
from tests.test_flexible import request_spec


def test_country_keeps_candidates_outside_routes():
    egypt = airports.countries(["VCE", "TSF"])["eg"]
    known = [a["code"] for a in egypt["airports"]]
    assert known[:2] == ["CAI", "SSH"]
    assert {"LXR", "HRG", "RMF", "MUH"} <= set(known)
    codes = known + [a["code"] for a in egypt["extra"]]
    assert "SPX" in codes
    assert len(codes) == len(set(codes))
    assert set(codes) == {
        c for c, info in airports._airport_metadata().items() if info["country"] == "EG"
    }
    spec = request_spec(origins=["VCE", "TSF"], destinations=codes)
    schedule = Schedule(spec, build_plan(spec, {})["destinations"])
    assert set(schedule.routes) == {(o, d) for o in spec.origins for d in codes}


def test_missing_routes_do_not_imply_direct_service(monkeypatch):
    monkeypatch.setattr(routes, "destinations", lambda origin: [])
    egypt = airports.countries(["cai", "spx"])["eg"]
    assert not egypt["linked"]
    assert not {"CAI", "SPX"} & {a["code"] for a in egypt["airports"] + egypt["extra"]}
