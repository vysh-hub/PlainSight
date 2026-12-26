"""API tests for the two analyze endpoints, including opt-in saving."""
import time

import pytest
from bson import ObjectId

from backend import app as api
from backend import db as store
from backend.sanitize import redact

POLICY_FIELDS = {"summary_simple", "key_takeaways", "policy_risk_score", "risk_level"}
COOKIE_FIELDS = {"site_domain", "risk_level", "summary", "flags", "facts"}
NOT_SAVED = {"saved": False, "record_id": None}


def policy_body(**changes):
    return {
        "url": "https://user:pw@example.com/privacy;jsessionid=SID?token=URLTOKEN#frag",
        "raw_text": "We collect your email address. RAW-MARKER. We share it with partners.",
        "captured_at": "2026-01-08T10:00:00.000Z",
        **changes,
    }


def cookie_body(**changes):
    # The shape buildCookieAnalyzerPayload() sends, plus a value it never should
    return {
        "site_domain": "www.example.com",
        "cookies": [{"name": "NAME-MARKER", "value": "VALUE-MARKER", "domain": ".tracker.net",
                     "expiry_days": 400, "secure": True, "sameSite": "lax"}],
        "consent_ui": {
            "accept_clicks": 1, "reject_clicks": 2, "manage_preferences_visible": True,
            "consent_required_to_proceed": False,
            "categories": [{"label": "Analytics", "description": "Analytics cookies", "prechecked": True}],
        },
        "cmp_detected": "unknown",
        **changes,
    }


ENDPOINTS = [
    ("/policy/analyze", policy_body, POLICY_FIELDS),
    ("/cookies/analyze", cookie_body, COOKIE_FIELDS),
]


def reset_connection():
    store.get_ready_db.cache_clear()
    store.get_client.cache_clear()


# ---------------- Default: no save ----------------
@pytest.mark.parametrize("extra", [{}, {"save": False}])
@pytest.mark.parametrize("path, body, fields", ENDPOINTS)
def test_nothing_touches_mongodb_unless_asked(client, monkeypatch, path, body, fields, extra):
    def fail(*args, **kwargs):
        pytest.fail("MongoDB was used without save=true")

    for name in ("get_client", "get_db", "get_ready_db"):
        monkeypatch.setattr(store, name, fail)

    response = client.post(path, json=body(**extra))
    assert response.status_code == 200
    assert NOT_SAVED.items() <= response.json().items()


# ---------------- Response compatibility ----------------
@pytest.mark.parametrize("path, body, fields", ENDPOINTS)
def test_existing_fields_are_kept_and_two_are_added(client, path, body, fields):
    assert set(client.post(path, json=body()).json()) == fields | {"saved", "record_id"}


def test_responses_match_the_engines(client):
    policy = policy_body()
    expected = api.run_policy_pipeline(api.PolicyInput(policy["url"], "", policy["raw_text"]))
    actual = client.post("/policy/analyze", json=policy).json()
    assert {k: actual[k] for k in POLICY_FIELDS} == {k: expected[k] for k in POLICY_FIELDS}

    expected = api.analyze_cookie_usage(api.CookieReq(**cookie_body()))
    actual = client.post("/cookies/analyze", json=cookie_body()).json()
    assert {k: actual[k] for k in COOKIE_FIELDS} == expected


# ---------------- Successful saves ----------------
def test_policy_is_saved(client, saving):
    body = client.post("/policy/analyze", json=policy_body(save=True)).json()
    doc = saving.policy_analyses.find_one({"_id": ObjectId(body["record_id"])})

    assert body["saved"] is True
    assert doc["url"] == "https://example.com/privacy"
    assert doc["policy_risk_score"] == body["policy_risk_score"]
    assert doc["captured_at"].isoformat() == "2026-01-08T10:00:00+00:00"
    for secret in ("RAW-MARKER", "URLTOKEN", "SID", "user:pw", "frag"):
        assert secret not in str(doc)


def test_cookies_are_saved(client, saving):
    body = client.post("/cookies/analyze", json=cookie_body(save=True)).json()
    doc = saving.cookie_analyses.find_one({"_id": ObjectId(body["record_id"])})

    assert body["saved"] is True
    assert body["risk_level"] == "high"  # response unchanged; only storage normalises
    assert doc["risk_level"] == "High"
    assert doc["facts"]["third_party_domains"] == [".tracker.net"]
    for secret in ("NAME-MARKER", "VALUE-MARKER"):
        assert secret not in str(doc)


# ---------------- Sanitizing LLM output ----------------
def fake_llm(monkeypatch, **changes):
    result = {
        "summary_simple": "Hi jo@mail.com, see https://x.com/a?sid=LEAK1 for details.",
        "key_takeaways": ["Call +1 (555) 010-9999"], "risks": ["session_token=LEAK2"],
        "red_flags": ["Key abc123def456ghi789jkl0"], **changes,
    }
    monkeypatch.setitem(api.run_policy_pipeline.__globals__, "openrouter_write_takeaways",
                        lambda text: result)
    return result


def test_llm_text_is_redacted_in_storage_only(client, saving, monkeypatch):
    llm = fake_llm(monkeypatch)
    body = client.post("/policy/analyze", json=policy_body(save=True)).json()
    doc = saving.policy_analyses.find_one()

    assert body["summary_simple"] == llm["summary_simple"]
    assert doc["summary_simple"] == "Hi [email removed], see https://x.com/a for details."
    assert doc["key_takeaways"] == ["Call [number removed]"]
    assert doc["risks"] == ["[token removed]"]
    assert doc["red_flags"] == ["Key [token removed]"]


def test_malformed_llm_output_is_not_saved(client, saving, monkeypatch):
    fake_llm(monkeypatch, key_takeaways="not a list")
    response = client.post("/policy/analyze", json=policy_body(save=True))
    assert response.status_code == 200
    assert NOT_SAVED.items() <= response.json().items()
    assert saving.policy_analyses.count_documents({}) == 0


@pytest.mark.parametrize("text", [
    "Data is kept for 12 months, or 180 days after 2024-01-15.",
    "Third-party cookies were detected from domains such as .tracker.net, .ads.example.com.",
    "Read https://example.com/hc/en-us/articles/privacy-policy-january-2024",
])
def test_ordinary_text_is_not_redacted(text):
    assert redact(text) == text


@pytest.mark.parametrize("text, leaked", [
    ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2ln-bmF0", "eyJ"),
    ("Authorization: Bearer abcd-efgh-ijkl", "abcd"),
    ("id 91d3ab56-1161-49e7-bfb9-c14a9003d568", "91d3ab56"),
    ("https://x.com/reset/abc123def456ghi789jkl0", "abc123"),
    ("card 4111 1111 1111 1111", "4111"),
    ("https://[broken?token=LEAK", "LEAK"),
])
def test_secrets_are_redacted(text, leaked):
    assert leaked not in redact(text)


@pytest.mark.parametrize("unit", ["a", "a.", "a-", "1 ", "token", "https://"])
def test_redaction_is_fast_on_hostile_input(unit):
    start = time.perf_counter()
    redact(unit * 10_000)
    assert time.perf_counter() - start < 0.5


# ---------------- Database outage ----------------
@pytest.mark.parametrize("path, body, fields", ENDPOINTS)
def test_outage_still_returns_the_analysis(client, outage, caplog, path, body, fields):
    normal = client.post(path, json=body()).json()
    response = client.post(path, json=body(save=True))

    assert response.status_code == 200
    assert response.json() == normal  # same analysis, saved: false
    assert "ServerSelectionTimeoutError" in caplog.text
    assert "MARKER" not in caplog.text


def test_saving_recovers_after_an_outage(client, db, monkeypatch):
    with monkeypatch.context() as down:
        down.setenv("MONGO_URI", "mongodb://localhost:1")
        down.setenv("MONGO_TIMEOUT_MS", "300")
        reset_connection()
        assert client.post("/policy/analyze", json=policy_body(save=True)).json()["saved"] is False
    store.get_client.cache_clear()  # back to the real address; get_ready_db is not reset
    monkeypatch.setenv("MONGO_DB_NAME", db.name)
    assert client.post("/policy/analyze", json=policy_body(save=True)).json()["saved"] is True
    store.get_ready_db.cache_clear()


# ---------------- Invalid input ----------------
def one_cookie(**changes):
    return {"cookies": [{**cookie_body()["cookies"][0], **changes}]}


@pytest.mark.parametrize("path, payload, field", [
    ("/policy/analyze", policy_body(raw_text=""), "raw_text"),
    ("/policy/analyze", policy_body(raw_text=" \n\t "), "raw_text"),
    ("/policy/analyze", policy_body(raw_text="x" * (api.MAX_POLICY_CHARS + 1)), "raw_text"),
    ("/policy/analyze", policy_body(url=""), "url"),
    ("/policy/analyze", policy_body(url="example.com/privacy"), "url"),
    ("/policy/analyze", policy_body(url="javascript:alert(1)"), "url"),
    ("/policy/analyze", policy_body(url="https://exa mple.com/"), "url"),
    ("/policy/analyze", policy_body(url="https://example.com:port/"), "url"),
    ("/policy/analyze", policy_body(url="https://[broken/"), "url"),
    ("/policy/analyze", policy_body(url="https://example.com/" + "x" * 4_096), "url"),
    ("/policy/analyze", policy_body(captured_at="yesterday"), "captured_at"),
    ("/policy/analyze", policy_body(save="yes"), "save"),
    ("/cookies/analyze", cookie_body(site_domain=""), "site_domain"),
    ("/cookies/analyze", cookie_body(site_domain="https://example.com/"), "site_domain"),
    ("/cookies/analyze", cookie_body(cookies=cookie_body()["cookies"] * 5_001), "cookies"),
    ("/cookies/analyze", cookie_body(**one_cookie(domain="a.com?token=x")), "domain"),
    ("/cookies/analyze", cookie_body(**one_cookie(expiry_days=-1)), "expiry_days"),
    ("/cookies/analyze", cookie_body(save=1), "save"),
], ids=lambda value: value if isinstance(value, str) else "")
def test_invalid_input_is_rejected(client, path, payload, field):
    response = client.post(path, json=payload)
    assert response.status_code == 422
    assert field in response.json()["detail"][0]["loc"]


def test_validation_errors_do_not_repeat_the_input(client):
    response = client.post("/policy/analyze", json=policy_body(url="ftp://SECRET-HOST/", save="SECRET-SAVE"))
    assert response.status_code == 422
    assert "SECRET" not in response.text and "MARKER" not in response.text


@pytest.mark.parametrize("domain", [".bbc.com", "localhost", "192.168.1.1", "[::1]", "my_host.example"])
def test_real_cookie_domains_are_accepted(client, domain):
    payload = cookie_body(site_domain=domain, **one_cookie(domain=domain, expiry_days=0))
    assert client.post("/cookies/analyze", json=payload).status_code == 200


def test_site_without_cookies_is_accepted(client):
    assert client.post("/cookies/analyze", json=cookie_body(cookies=[])).status_code == 200
