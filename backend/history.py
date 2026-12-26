"""Read and delete saved analyses.

These routes never create collections or indexes; only saving does that.
"""
from datetime import datetime
from typing import Annotated, Literal, Optional, Union

from fastapi import APIRouter, HTTPException, Path, Query
from pydantic import BaseModel, Field

from backend import db as store
from backend.schemas import CookieAnalysisDoc, PolicyAnalysisDoc, RiskLevel, SiteDomain

router = APIRouter(tags=["history"])

AnalysisId = Annotated[str, Path(pattern=r"^[0-9a-f]{24}$")]
AnalysisType = Literal["policy", "cookie"]


class SavedPolicy(PolicyAnalysisDoc):
    id: str
    type: Literal["policy"]


class SavedCookies(CookieAnalysisDoc):
    id: str
    type: Literal["cookie"]


SavedAnalysis = Annotated[Union[SavedPolicy, SavedCookies], Field(discriminator="type")]


class AnalysisPage(BaseModel):
    items: list[SavedAnalysis]
    total: int  # matches across all pages
    limit: int
    offset: int


class RiskCounts(BaseModel):
    total: int = 0
    Low: int = 0
    Medium: int = 0
    High: int = 0


class Stats(BaseModel):
    sites: int  # distinct sites with any saved analysis
    policy: RiskCounts
    cookie: RiskCounts
    last_saved_at: Optional[datetime]


@router.get("/analyses", response_model=AnalysisPage)
def list_analyses(
    type: Optional[AnalysisType] = None,
    site_domain: Optional[SiteDomain] = None,
    risk_level: Optional[RiskLevel] = None,
    content_changed: Optional[bool] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=10_000)] = 0,
):
    """Saved analyses, newest first."""
    filters = {
        "site_domain": site_domain, "risk_level": risk_level, "content_changed": content_changed,
    }
    query = {key: value for key, value in filters.items() if value is not None}
    items, total = store.list_analyses(store.get_db(), query, type, limit, offset)
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/analyses/{analysis_id}", response_model=SavedAnalysis)
def get_analysis(analysis_id: AnalysisId):
    found = store.get_analysis(store.get_db(), analysis_id)
    if found is None:
        raise HTTPException(status_code=404, detail="Analysis not found")
    return found


@router.delete("/analyses/{analysis_id}", status_code=204)
def delete_analysis(analysis_id: AnalysisId) -> None:
    if not store.delete_analysis(store.get_db(), analysis_id):
        raise HTTPException(status_code=404, detail="Analysis not found")


@router.get("/stats", response_model=Stats)
def get_stats():
    return store.get_stats(store.get_db())
