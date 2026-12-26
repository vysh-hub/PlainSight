"""Tests for the history, stats and health endpoints and change detection."""
import pytest
from bson import ObjectId

from backend import db as store
from backend.tests.test_api import cookie_body, policy_body

MISSING_ID = "0" * 24


def save_policy(client, site="example.com", text="We collect your email address.", **changes):
    body = policy_body(url=f"https://{site}/privacy", raw_text=text, save=True, **changes)
    return client.post("/policy/analyze", json=body).json()["record_id"]


def save_cookies(client, site="example.com", **changes):
    body = cookie_body(site_domain=site, save=True, **changes)
    return client.post("/cookies/analyze", json=body).json()["record_id"]


def ids(response):
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


# ---------------- List ----------------
def test_empty_history(client, saving):
    assert client.get("/analyses").json() == {"items": [], "total": 0, "limit": 20, "offset": 0}


def test_list_merges_both_types_newest_first(client, saving):
    expected = [save_policy(client), save_cookies(client), save_policy(client)][::-1]
    response = client.get("/analyses")
    assert ids(response) == expected
    assert [item["type"] for item in response.json()["items"]] == ["policy", "cookie", "policy"]


def test_pages_cover_everything_once_even_with_equal_timestamps(client, saving):
    saved = {save_policy(client) for _ in range(4)} | {save_cookies(client) for _ in range(3)}
    same_time = saving.policy_analyses.find_one()["created_at"]
    for collection in store.COLLECTIONS.values():
        saving[collection].update_many({}, {"$set": {"created_at": same_time}})

    pages = [ids(client.get("/analyses", params={"limit": 2, "offset": n})) for n in (0, 2, 4, 6, 8)]
    assert [len(page) for page in pages] == [2, 2, 2, 1, 0]
    assert {i for page in pages for i in page} == saved
    assert client.get("/analyses", params={"limit": 2}).json()["total"] == 7


def test_filters(client, saving):
    a, b, c = save_policy(client, "a.com"), save_policy(client, "b.com"), save_cookies(client, "a.com")
    risk = client.get(f"/analyses/{a}").json()["risk_level"]

    assert ids(client.get("/analyses?type=policy")) == [b, a]
    assert ids(client.get("/analyses?type=cookie")) == [c]
    assert ids(client.get("/analyses?site_domain=A.com")) == [c, a]
    assert ids(client.get(f"/analyses?type=policy&risk_level={risk.lower()}")) == [b, a]
    assert ids(client.get("/analyses?risk_level=High")) == [c]


@pytest.mark.parametrize("params", [
    "limit=0", "limit=101", "offset=-1", "type=other", "risk_level=Severe", "site_domain=a%20b",
])
def test_invalid_filters_are_rejected(client, params):
    assert client.get(f"/analyses?{params}").status_code == 422


# ---------------- Detail and delete ----------------
def test_detail_returns_the_full_record(client, saving):
    policy = client.get(f"/analyses/{save_policy(client)}").json()
    cookies = client.get(f"/analyses/{save_cookies(client)}").json()

    assert policy["type"] == "policy" and policy["url"] == "https://example.com/privacy"
    assert len(policy["key_takeaways"]) == 6
    assert policy["created_at"].endswith("Z")
    assert cookies["type"] == "cookie" and cookies["facts"]["third_party_domains"] == [".tracker.net"]
    assert "_id" not in policy and "raw_text" not in policy


def test_delete_removes_only_that_record(client, saving):
    policy, cookies = save_policy(client), save_cookies(client)
    assert client.delete(f"/analyses/{cookies}").status_code == 204
    assert client.get(f"/analyses/{cookies}").status_code == 404
    assert client.delete(f"/analyses/{cookies}").status_code == 404
    assert ids(client.get("/analyses")) == [policy]


@pytest.mark.parametrize("method", ["get", "delete"])
def test_missing_and_malformed_ids(client, saving, method):
    assert getattr(client, method)(f"/analyses/{MISSING_ID}").status_code == 404
    assert getattr(client, method)("/analyses/not-an-id").status_code == 422


# ---------------- Change detection ----------------
def test_policy_change_is_recorded(client, saving):
    first = save_policy(client, text="We share data.")
    same = save_policy(client, text="We  share\ndata.")
    changed = save_policy(client, text="We sell data.")
    other_site = save_policy(client, "other.com", text="We sell data.")

    flags = {i["id"]: i["content_changed"] for i in client.get("/analyses").json()["items"]}
    assert flags == {first: None, same: False, changed: True, other_site: None}
    assert ids(client.get("/analyses?content_changed=true")) == [changed]


def test_cookie_change_is_recorded(client, saving):
    save_cookies(client)
    same = save_cookies(client)
    changed = save_cookies(client, cookies=[])
    flags = {i["id"]: i["content_changed"] for i in client.get("/analyses").json()["items"]}
    assert flags[same] is False and flags[changed] is True


# ---------------- Stats and health ----------------
def test_stats(client, saving):
    save_policy(client, "a.com"), save_policy(client, "b.com"), save_cookies(client, "a.com")
    risk = saving.policy_analyses.find_one()["risk_level"]
    stats = client.get("/stats").json()

    assert stats["sites"] == 2
    assert stats["policy"]["total"] == stats["policy"][risk] == 2
    assert stats["cookie"] == {"total": 1, "Low": 0, "Medium": 0, "High": 1}
    assert stats["last_saved_at"].endswith("Z")


def test_stats_when_empty(client, saving):
    empty = {"total": 0, "Low": 0, "Medium": 0, "High": 0}
    assert client.get("/stats").json() == {
        "sites": 0, "policy": empty, "cookie": empty, "last_saved_at": None,
    }


def test_health_reports_the_database(client, saving):
    assert client.get("/health").json() == {"ok": True, "database": "up"}


def test_outage(client, outage):
    assert client.get("/health").json() == {"ok": True, "database": "down"}
    for path in ("/analyses", f"/analyses/{MISSING_ID}", "/stats"):
        response = client.get(path)
        assert response.status_code == 503
        assert response.json() == {"detail": "Database unavailable"}
    assert client.delete(f"/analyses/{MISSING_ID}").status_code == 503


# ---------------- Safety ----------------
def test_reading_creates_nothing_and_ignores_legacy_collections(client, test_db, monkeypatch):
    name = f"{test_db.name}_legacy"
    legacy = test_db.client[name]
    monkeypatch.setenv("MONGO_DB_NAME", name)
    try:
        old_id = legacy.polocies.insert_one({"url": "x", "raw_text": "OLD", "_id": ObjectId()}).inserted_id
        assert ids(client.get("/analyses")) == []
        assert client.get("/stats").json()["sites"] == 0
        assert client.delete(f"/analyses/{old_id}").status_code == 404
        assert legacy.list_collection_names() == ["polocies"]
        assert legacy.polocies.count_documents({}) == 1
    finally:
        test_db.client.drop_database(name)


@pytest.mark.parametrize("origin, allowed", [
    ("chrome-extension://" + "a" * 32, True), ("https://evil.example", False),
])
def test_only_extensions_may_read_from_a_browser(client, origin, allowed):
    response = client.get("/", headers={"Origin": origin})
    assert (response.headers.get("access-control-allow-origin") == origin) is allowed
    preflight = client.options(f"/analyses/{MISSING_ID}", headers={
        "Origin": origin, "Access-Control-Request-Method": "DELETE"})
    assert (preflight.status_code == 200) is allowed
