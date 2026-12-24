"""Google's cookie consent page: reuse saved cookies, reject only, never read as zero flights."""

import json
import threading
import time
from types import SimpleNamespace

import pytest

from flightcore import consent
from flightcore.consent import ConsentError, is_consent_page
from flightcore.flexible import build_plan
from flightcore.flexible_jobs import JobManager
from flightcore.live_quotes import CONSENT_STOP, LiveConsent, LiveQuotes
from tests.test_flexible import null_results_payload, request_spec, shopping_html

# conftest replaces get_cookies for every test; these tests check the real one.
real_get_cookies = consent.get_cookies

# Shortened shapes of the two pages Google redirects to (consent.google.com).
OLD_PAGE = (
    '<html><head><meta content="https://consent.google.com/ml"></head><body>'
    '<form action="https://consent.google.com/save" method="POST">'
    '<input type="hidden" name="bl" value="boq_1"><input type="hidden" name="x" value="8">'
    '<input type="hidden" name="set_eom" value="true"><button>Reject all</button></form>'
    '<form action="https://consent.google.com/save" method="POST">'
    '<input type="hidden" name="set_eom" value="false"><button>Accept all</button></form>'
    "</body></html>"
)
NEW_PAGE = (
    '<!doctype html><html><head><base href="https://consent.google.com/c/">'
    "<script>window['ppConfig'] = {productName: 'ConsentPrimitiveSignedoutStandaloneUi'}"
    '</script></head><body><button aria-label="Reject all">Reject all</button>'
    '<button aria-label="Accept all">Accept all</button></body></html>'
)
FLIGHTS_PAGE = shopping_html(null_results_payload())


@pytest.fixture
def fresh_consent(monkeypatch, tmp_path):
    """No cookies in memory, the cache in a temporary folder."""
    monkeypatch.setenv("FLIGHT_FINDER_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(consent, "_cookies", None)
    monkeypatch.setattr(consent, "_failed", None)
    return tmp_path


def save_cookies(folder, cookies, days_ago):
    blob = {"ts": time.time() - days_ago * 24 * 3600, "cookies": cookies}
    (folder / "google_consent.json").write_text(json.dumps(blob))


def fake_consent_site(monkeypatch, page, cookies=None):
    """primp as seen by the handshake: one page, a save endpoint, a cookie jar."""
    import primp

    posts = []

    class Client:
        def __init__(self, **kwargs):
            pass

        def get(self, url, **kwargs):
            return SimpleNamespace(text=page)

        def post(self, url, data=None, **kwargs):
            posts.append(data)

        def get_cookies(self, url):
            return dict(cookies or {}) if posts else {}

    monkeypatch.setattr(primp, "Client", Client)
    return posts


@pytest.mark.parametrize("page", [OLD_PAGE, NEW_PAGE])
def test_both_consent_pages_are_recognised(page):
    assert is_consent_page(page)


def test_a_flights_page_is_not_a_consent_page():
    assert not is_consent_page(FLIGHTS_PAGE)


def test_saved_cookies_are_reused_after_a_week_without_asking_google(fresh_consent, monkeypatch):
    save_cookies(fresh_consent, {"SOCS": "saved"}, days_ago=9)

    def handshake(*args):
        raise AssertionError("cookies Google still accepts must not be replaced")

    monkeypatch.setattr(consent, "_perform_handshake", handshake)
    assert real_get_cookies() == {"SOCS": "saved"}


def test_a_failed_handshake_keeps_the_saved_cookies(fresh_consent, monkeypatch):
    save_cookies(fresh_consent, {"SOCS": "old"}, days_ago=400)  # past our cache limit
    fake_consent_site(monkeypatch, NEW_PAGE)
    assert real_get_cookies() == {"SOCS": "old"}


def test_the_new_consent_page_is_never_accepted(fresh_consent, monkeypatch):
    posts = fake_consent_site(monkeypatch, NEW_PAGE, cookies={"SOCS": "x"})
    with pytest.raises(ConsentError):
        consent._perform_handshake("IT", "EUR")
    assert posts == []  # nothing sent: neither accept nor a guessed reject


def test_the_old_consent_form_is_rejected_and_its_cookies_saved(fresh_consent, monkeypatch):
    posts = fake_consent_site(monkeypatch, OLD_PAGE, cookies={"SOCS": "rejected", "NID": "x"})
    assert real_get_cookies() == {"SOCS": "rejected"}
    assert posts == [{"bl": "boq_1", "x": "8", "set_eom": "true"}]  # the "Reject all" form
    saved = json.loads((fresh_consent / "google_consent.json").read_text())
    assert saved["cookies"] == {"SOCS": "rejected"}


def test_renewal_runs_once_for_requests_rejected_together(fresh_consent, monkeypatch):
    calls = []

    def handshake(*args):
        calls.append(args)
        time.sleep(0.05)
        return {"SOCS": "new"}

    monkeypatch.setattr(consent, "_perform_handshake", handshake)
    monkeypatch.setattr(consent, "_cookies", {"SOCS": "old"})
    got = []
    threads = [
        threading.Thread(target=lambda: got.append(consent.renew({"SOCS": "old"})))
        for _ in range(3)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(calls) == 1 and got == [{"SOCS": "new"}] * 3


def test_a_failed_renewal_is_not_repeated_by_the_next_request(fresh_consent, monkeypatch):
    save_cookies(fresh_consent, {"SOCS": "old"}, days_ago=1)
    posts = fake_consent_site(monkeypatch, NEW_PAGE)
    monkeypatch.setattr(consent, "_cookies", {"SOCS": "old"})
    calls = []
    original = consent._perform_handshake
    monkeypatch.setattr(consent, "_perform_handshake", lambda *a: calls.append(a) or original(*a))
    for _ in range(2):
        with pytest.raises(ConsentError):
            consent.renew({"SOCS": "old"})
    assert len(calls) == 1 and posts == []
    # The saved cookies stay: a passing refusal must not leave us without them.
    assert json.loads((fresh_consent / "google_consent.json").read_text())["cookies"]


# The search side


def google_answers(monkeypatch, pages):
    """primp as seen by the search: hands out the pages in order."""
    import primp

    asked = []

    def get(*args, **kwargs):
        asked.append(args)
        page = pages.pop(0) if len(pages) > 1 else pages[0]
        return SimpleNamespace(status_code=200, text=page)

    monkeypatch.setattr(primp, "Client", lambda **kwargs: SimpleNamespace(get=get))
    return asked


def test_renewed_cookies_are_used_to_ask_once_more(monkeypatch):
    asked = google_answers(monkeypatch, [NEW_PAGE, FLIGHTS_PAGE])
    renewed = []
    monkeypatch.setattr(consent, "renew", lambda rejected: renewed.append(rejected) or {})
    live = LiveQuotes()
    result = live.search("VCE", "ADB", "2026-09-18", request_spec())
    assert result["empty"] is True and len(asked) == 2 and len(renewed) == 1
    assert live.stats["consent_pages"] == 1


def test_a_second_consent_page_stops_instead_of_reading_zero_flights(monkeypatch):
    asked = google_answers(monkeypatch, [OLD_PAGE])
    monkeypatch.setattr(consent, "renew", lambda rejected: {})
    live = LiveQuotes()
    with pytest.raises(LiveConsent, match="consenso ai cookie"):
        live.search("VCE", "ADB", "2026-09-18", request_spec())
    assert len(asked) == 2 and live.stats["consent_pages"] == 2


def test_a_renewal_that_fails_stops_without_asking_again(monkeypatch):
    asked = google_answers(monkeypatch, [NEW_PAGE])

    def renew(rejected):
        raise ConsentError("new page")

    monkeypatch.setattr(consent, "renew", renew)
    with pytest.raises(LiveConsent):
        LiveQuotes().search("VCE", "ADB", "2026-09-18", request_spec())
    assert len(asked) == 1


def test_a_search_google_keeps_asking_consent_for_stops_with_a_clear_error(tmp_path, monkeypatch):
    asked = google_answers(monkeypatch, [NEW_PAGE])

    def renew(rejected):
        raise ConsentError("new page")

    monkeypatch.setattr(consent, "renew", renew)
    r = request_spec(end_date="2026-10-31", destinations=["BCN", "MAD", "LIS"])
    manager = JobManager(tmp_path / "jobs.db", LiveQuotes())
    manager._launch = lambda job_id: None
    job_id = manager.create(r, build_plan(r, {}))
    manager.run(job_id)
    job = manager.get(job_id)
    assert job["status"] == "blocked" and job["issues"] == [CONSENT_STOP]
    assert job["results"] == {} and job["completed"] == 0
    assert not job.get("empty_searches")  # no consent page counted as "no flights"
    assert len(asked) <= 4  # stops at once instead of asking Google on
