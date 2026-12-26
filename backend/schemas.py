"""Shapes of the documents stored in MongoDB.

These models are an allow-list: any field not declared here (raw policy text,
cookie names or values, ...) is dropped before a document is written.
"""
from datetime import datetime, timezone
from typing import Annotated, Literal, Optional

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

from backend.sanitize import redact

# A hostname or IP address, with the leading dot browsers put on cookie domains
HOSTNAME_PATTERN = r"^(\.?[\w-]+(\.[\w-]+)*\.?|\[?[0-9a-fA-F:.]+\]?)$"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _to_utc(value: datetime) -> datetime:
    """Convert to UTC. A time without an offset is assumed to be UTC already."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _title_case(value):
    """The policy engine returns "High" and the cookie engine "high"; store "High"."""
    return value.capitalize() if isinstance(value, str) else value


UtcDatetime = Annotated[datetime, AfterValidator(_to_utc)]
RiskLevel = Annotated[Literal["Low", "Medium", "High"], BeforeValidator(_title_case)]
Sha256Hex = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


Hostname = Annotated[str, Field(max_length=255, pattern=HOSTNAME_PATTERN)]
SiteDomain = Annotated[Hostname, AfterValidator(str.lower)]
SafeText = Annotated[str, AfterValidator(redact)]  # free text, redacted before storage


class StoredModel(BaseModel):
    model_config = ConfigDict(extra="ignore")


class PolicyAnalysisDoc(StoredModel):
    """One document in `policy_analyses`."""

    url: str = Field(min_length=1)
    site_domain: SiteDomain
    title: SafeText = ""
    is_policy_page: bool
    summary_simple: SafeText
    key_takeaways: list[SafeText]
    risks: list[SafeText]
    red_flags: list[SafeText]
    policy_risk_score: int = Field(ge=0, le=10)
    risk_level: RiskLevel
    content_hash: Sha256Hex  # hash of the policy text
    content_changed: Optional[bool] = None  # versus the previous save; None if first
    captured_at: Optional[UtcDatetime] = None  # when the browser read the page
    created_at: UtcDatetime = Field(default_factory=utc_now)  # when it was saved


class CookieFacts(StoredModel):
    third_party_domains: list[Hostname] = []
    max_retention_days: Optional[int] = Field(default=None, ge=0)
    category_mismatch_reason: Optional[SafeText] = None


class CookieAnalysisDoc(StoredModel):
    """One document in `cookie_analyses`."""

    site_domain: SiteDomain
    risk_level: RiskLevel
    summary: SafeText
    flags: list[SafeText]
    facts: CookieFacts
    content_hash: Sha256Hex  # hash of the findings
    content_changed: Optional[bool] = None
    created_at: UtcDatetime = Field(default_factory=utc_now)
