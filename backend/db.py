"""MongoDB persistence for analysis results.

Nothing connects or writes on import. Data is stored only when a caller
explicitly calls one of the save_* functions.
"""
import hashlib
import json
import re
from functools import lru_cache
from typing import Any, Optional, Union
from urllib.parse import urlsplit

from bson import ObjectId
from pymongo import ASCENDING, DESCENDING, IndexModel, MongoClient
from pymongo.database import Database

from backend.config import load_settings
from backend.sanitize import strip_url
from backend.schemas import HOSTNAME_PATTERN, CookieAnalysisDoc, PolicyAnalysisDoc

StoredAnalysis = Union[PolicyAnalysisDoc, CookieAnalysisDoc]

POLICY_COLLECTION = "policy_analyses"
COOKIE_COLLECTION = "cookie_analyses"
COLLECTIONS = {"policy": POLICY_COLLECTION, "cookie": COOKIE_COLLECTION}

# _id breaks ties between equal timestamps, so pages never repeat or skip a row.
NEWEST_FIRST = [("created_at", DESCENDING), ("_id", DESCENDING)]


# ---------------- Connection ----------------
@lru_cache(maxsize=1)
def get_client() -> MongoClient:
    """Return one shared client; MongoClient is thread-safe and pools connections."""
    settings = load_settings()
    return MongoClient(
        settings.mongo_uri,
        serverSelectionTimeoutMS=settings.mongo_timeout_ms,
        timeoutMS=settings.mongo_timeout_ms,  # limit for a whole operation
        tz_aware=True,  # return datetimes marked as UTC
    )


def get_db() -> Database:
    return get_client()[load_settings().mongo_db_name]


def ping(db: Database) -> None:
    """Raise a PyMongoError if MongoDB cannot be reached."""
    db.command("ping")


def init_db(db: Database) -> None:
    """Create the indexes, and with them the collections. Safe to run repeatedly."""
    db[POLICY_COLLECTION].create_indexes([
        # Latest analysis of one policy, for change detection
        IndexModel([("url", ASCENDING), ("created_at", DESCENDING), ("_id", DESCENDING)], name="url_recent"),
        # History for one site
        IndexModel([("site_domain", ASCENDING), ("created_at", DESCENDING), ("_id", DESCENDING)], name="site_recent"),
        # Full history, newest first
        IndexModel([("created_at", DESCENDING), ("_id", DESCENDING)], name="recent"),
    ])
    db[COOKIE_COLLECTION].create_indexes([
        IndexModel([("site_domain", ASCENDING), ("created_at", DESCENDING), ("_id", DESCENDING)], name="site_recent"),
        IndexModel([("created_at", DESCENDING), ("_id", DESCENDING)], name="recent"),
    ])


@lru_cache(maxsize=1)
def get_ready_db() -> Database:
    """Return the database with its indexes in place.

    The setup runs on the first save. Failures are not cached, so saving
    recovers by itself once MongoDB is back.
    """
    db = get_db()
    init_db(db)
    return db


# ---------------- Hashing and URLs ----------------
def hash_policy_text(raw_text: str) -> str:
    """SHA-256 of the policy text, ignoring differences in whitespace."""
    normalized = " ".join(raw_text.split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def hash_cookie_findings(result: dict[str, Any]) -> str:
    """SHA-256 of the cookie findings, independent of key and list order.

    max_retention_days is left out: it counts down daily, so including it
    would make an unchanged site look different every day.
    """
    findings = {
        "site_domain": result["site_domain"].lower(),
        "risk_level": result["risk_level"].lower(),
        "flags": sorted(result["flags"]),
        "third_party_domains": sorted(result["facts"].get("third_party_domains", [])),
    }
    canonical = json.dumps(findings, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def clean_url(url: str) -> tuple[str, str]:
    """Return (url, hostname), with credentials and tokens stripped from the URL.

    Raises ValueError if it is not an absolute http(s) URL.
    """
    url = url.strip()
    try:
        parts = urlsplit(url)
        parts.port  # raises ValueError if the port is invalid
        valid = parts.scheme in {"http", "https"} and re.match(HOSTNAME_PATTERN, parts.hostname or "")
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("url must be an absolute http(s) URL")
    return strip_url(url), parts.hostname


# ---------------- Writes ----------------
def _insert(db: Database, collection: str, doc: StoredAnalysis, same_source: dict[str, str]) -> str:
    """Insert `doc`, noting whether its content differs from the previous save."""
    previous = db[collection].find_one(same_source, {"content_hash": 1}, sort=NEWEST_FIRST)
    if previous:
        doc.content_changed = previous["content_hash"] != doc.content_hash
    return str(db[collection].insert_one(doc.model_dump()).inserted_id)


def save_policy_analysis(db: Database, result: dict[str, Any], content_hash: str) -> str:
    """Store a policy pipeline result and return its id.

    Takes the hash rather than the text, so raw policy text never gets here.
    """
    url, site_domain = clean_url(result["url"])
    doc = PolicyAnalysisDoc.model_validate(
        {**result, "url": url, "site_domain": site_domain, "content_hash": content_hash}
    )
    return _insert(db, POLICY_COLLECTION, doc, {"url": doc.url})


def save_cookie_analysis(db: Database, result: dict[str, Any]) -> str:
    """Store a cookie engine result and return its id."""
    doc = CookieAnalysisDoc.model_validate(
        {**result, "content_hash": hash_cookie_findings(result)}
    )
    return _insert(db, COOKIE_COLLECTION, doc, {"site_domain": doc.site_domain})


# ---------------- Reads ----------------
def _with_id(doc: dict[str, Any], kind: str) -> dict[str, Any]:
    return {**doc, "id": str(doc.pop("_id")), "type": kind}


def list_analyses(
    db: Database, query: dict[str, Any], kind: Optional[str], limit: int, offset: int
) -> tuple[list[dict[str, Any]], int]:
    """Return one page of saved analyses, newest first, and the total matching.

    Each collection sorts by index and gives up only the rows the page could
    need, so the final merge sort stays small.
    """
    def branch(name: str) -> list[dict[str, Any]]:
        return [
            {"$match": query},
            {"$sort": dict(NEWEST_FIRST)},
            {"$limit": offset + limit},
            {"$set": {"type": name}},
        ]

    kinds = [kind] if kind else list(COLLECTIONS)
    pipeline = branch(kinds[0])
    for other in kinds[1:]:
        pipeline.append({"$unionWith": {"coll": COLLECTIONS[other], "pipeline": branch(other)}})
    pipeline += [{"$sort": dict(NEWEST_FIRST)}, {"$skip": offset}, {"$limit": limit}]

    rows = db[COLLECTIONS[kinds[0]]].aggregate(pipeline)
    total = sum(db[COLLECTIONS[name]].count_documents(query) for name in kinds)
    return [_with_id(row, row["type"]) for row in rows], total


def get_analysis(db: Database, analysis_id: str) -> Optional[dict[str, Any]]:
    for kind, collection in COLLECTIONS.items():
        doc = db[collection].find_one({"_id": ObjectId(analysis_id)})
        if doc:
            return _with_id(doc, kind)
    return None


def delete_analysis(db: Database, analysis_id: str) -> bool:
    """Delete one analysis. Returns False if there was none with this id."""
    key = {"_id": ObjectId(analysis_id)}
    return any(db[name].delete_one(key).deleted_count for name in COLLECTIONS.values())


def get_stats(db: Database) -> dict[str, Any]:
    stats: dict[str, Any] = {}
    sites: set[str] = set()
    saved_times = []
    for kind, collection in COLLECTIONS.items():
        groups = db[collection].aggregate([
            {"$group": {"_id": "$risk_level", "count": {"$sum": 1}, "last": {"$max": "$created_at"}}}
        ])
        counts = {}
        for group in groups:
            counts[group["_id"]] = group["count"]
            saved_times.append(group["last"])
        stats[kind] = {"total": sum(counts.values()), **counts}
        sites.update(db[collection].distinct("site_domain"))
    return {**stats, "sites": len(sites), "last_saved_at": max(saved_times, default=None)}
