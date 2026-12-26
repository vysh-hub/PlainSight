"""Database-layer tests. See conftest.py for the test database."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from bson import ObjectId
from pydantic import ValidationError
from pymongo import MongoClient
from pymongo.errors import ServerSelectionTimeoutError

from backend import db as store
from backend.config import load_settings
from cookie_analyzer.core.engine import analyze_cookie_usage
from cookie_analyzer.core.schemas import Category, ConsentUI, Cookie, CookieAnalyzerInput

# Same import path that backend/app.py sets up for the policy pipeline
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "policy" / "src"))
from pipeline.run_pipeline import run_policy_pipeline  # noqa: E402
from pipeline.types import PolicyInput  # noqa: E402

RAW_TEXT = "We collect your email address. UNIQUE-RAW-MARKER. We share it with partners."


@pytest.fixture
def policy_result(monkeypatch):
    # No key means no LLM call: the test stays offline and repeatable.
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    return run_policy_pipeline(PolicyInput(
        url="https://user:pw@Example.com/privacy?token=secret#top",
        title="Privacy",
        raw_text=RAW_TEXT,
        captured_at="2026-01-08T10:00:00+05:30",
    ))


@pytest.fixture
def cookie_result():
    return analyze_cookie_usage(CookieAnalyzerInput(
        site_domain="example.com",
        cookies=[Cookie("COOKIE-NAME-MARKER", ".tracker.net", 400, True, "lax")],
        consent_ui=ConsentUI(1, 2, True, False, [Category("Analytics", "Analytics", True)]),
        cmp_detected="unknown",
    ))


# ---------------- Real engine output, saved and read back ----------------
def test_policy_analysis_round_trip(db, policy_result):
    new_id = store.save_policy_analysis(db, policy_result, store.hash_policy_text(RAW_TEXT))
    saved = db.policy_analyses.find_one({"_id": ObjectId(new_id)})

    assert saved["url"] == "https://example.com/privacy"
    assert saved["site_domain"] == "example.com"
    assert saved["content_hash"] == store.hash_policy_text(RAW_TEXT)
    for key in ("summary_simple", "key_takeaways", "risks", "red_flags",
                "policy_risk_score", "risk_level", "is_policy_page"):
        assert saved[key] == policy_result[key]


def test_cookie_analysis_round_trip(db, cookie_result):
    new_id = store.save_cookie_analysis(db, cookie_result)
    saved = db.cookie_analyses.find_one({"_id": ObjectId(new_id)})

    assert cookie_result["risk_level"] == "high"
    assert saved["risk_level"] == "High"
    assert saved["flags"] == cookie_result["flags"]
    assert saved["facts"]["third_party_domains"] == [".tracker.net"]
    assert saved["facts"]["max_retention_days"] == 400


# ---------------- Privacy ----------------
def test_sensitive_input_is_never_stored(db, policy_result, cookie_result):
    policy_result["raw_text"] = RAW_TEXT
    cookie_result["cookies"] = [{"name": "COOKIE-NAME-MARKER", "value": "VALUE-MARKER"}]
    cookie_result["facts"]["cookie_values"] = ["VALUE-MARKER"]
    store.save_policy_analysis(db, policy_result, store.hash_policy_text(RAW_TEXT))
    store.save_cookie_analysis(db, cookie_result)

    stored = str(list(db.policy_analyses.find()) + list(db.cookie_analyses.find()))
    for secret in ("UNIQUE-RAW-MARKER", "COOKIE-NAME-MARKER", "VALUE-MARKER", "secret", "user:pw"):
        assert secret not in stored


# ---------------- Timestamps ----------------
def test_timestamps_are_utc(db, policy_result):
    store.save_policy_analysis(db, policy_result, store.hash_policy_text(RAW_TEXT))
    saved = db.policy_analyses.find_one()

    assert saved["captured_at"] == datetime(2026, 1, 8, 4, 30, tzinfo=timezone.utc)
    assert saved["created_at"].utcoffset() == timedelta(0)
    assert abs(datetime.now(timezone.utc) - saved["created_at"]) < timedelta(minutes=1)


# ---------------- Hashing ----------------
def test_policy_hash_ignores_whitespace_but_not_wording():
    assert store.hash_policy_text("We  share\n\ndata ") == store.hash_policy_text("We share data")
    assert store.hash_policy_text("We share data") != store.hash_policy_text("We sell data")


def test_cookie_hash_ignores_expiry_countdown_but_not_new_flags(cookie_result):
    before = store.hash_cookie_findings(cookie_result)
    cookie_result["facts"]["max_retention_days"] -= 1
    assert store.hash_cookie_findings(cookie_result) == before
    cookie_result["flags"].append("forced_consent")
    assert store.hash_cookie_findings(cookie_result) != before


# ---------------- Validation ----------------
@pytest.mark.parametrize("change", [
    {"policy_risk_score": 11}, {"risk_level": "Severe"}, {"key_takeaways": "not a list"},
])
def test_invalid_result_is_rejected(db, policy_result, change):
    with pytest.raises(ValidationError):
        store.save_policy_analysis(db, {**policy_result, **change}, store.hash_policy_text("x"))
    assert db.policy_analyses.count_documents({}) == 0


@pytest.mark.parametrize("url", ["", "example.com/privacy", "javascript:alert(1)"])
def test_invalid_url_is_rejected(url):
    with pytest.raises(ValueError):
        store.clean_url(url)


# ---------------- Queries and indexes ----------------
def test_latest_analysis_is_returned_and_history_is_kept(db, policy_result):
    store.save_policy_analysis(db, policy_result, store.hash_policy_text("old"))
    db.policy_analyses.update_one({}, {"$set": {"created_at": datetime(2026, 1, 1, tzinfo=timezone.utc)}})
    store.save_policy_analysis(db, policy_result, store.hash_policy_text("new"))

    items, total = store.list_analyses(db, {}, "policy", limit=1, offset=0)
    assert items[0]["content_hash"] == store.hash_policy_text("new")
    assert total == 2


def test_indexes_exist_and_init_is_repeatable(db):
    store.init_db(db)
    assert set(db.policy_analyses.index_information()) == {"_id_", "url_recent", "site_recent", "recent"}
    assert set(db.cookie_analyses.index_information()) == {"_id_", "site_recent", "recent"}


@pytest.mark.parametrize("collection, query, index", [
    ("policy_analyses", {"url": "https://example.com/privacy"}, "url_recent"),
    ("policy_analyses", {"site_domain": "example.com"}, "site_recent"),
    ("policy_analyses", {}, "recent"),
    ("cookie_analyses", {"site_domain": "example.com"}, "site_recent"),
    ("cookie_analyses", {}, "recent"),
])
def test_queries_use_the_intended_index(db, collection, query, index):
    plan = str(db[collection].find(query).sort(store.NEWEST_FIRST).explain()["queryPlanner"]["winningPlan"])
    assert f"'indexName': '{index}'" in plan
    assert "'SORT'" not in plan  # order comes from the index, not an in-memory sort


# ---------------- Configuration and outages ----------------
def test_settings_come_from_environment_and_hide_the_uri(monkeypatch):
    monkeypatch.setenv("MONGO_URI", "mongodb://user:hunter2@db.example:27017")
    monkeypatch.setenv("MONGO_DB_NAME", "custom")
    settings = load_settings()
    assert settings.mongo_uri.endswith("db.example:27017")
    assert settings.mongo_db_name == "custom"
    assert "hunter2" not in repr(settings)

    monkeypatch.setenv("MONGO_TIMEOUT_MS", "soon")
    with pytest.raises(ValueError):
        load_settings()


def test_unreachable_database_raises():
    # Port 1 has no MongoDB listening
    with MongoClient("mongodb://localhost:1", serverSelectionTimeoutMS=300) as client:
        with pytest.raises(ServerSelectionTimeoutError):
            store.ping(client["unused"])
