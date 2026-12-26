import logging
import os
import sys
from datetime import datetime
from typing import Annotated, Any, Callable, Optional
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool, field_validator
from pymongo.errors import PyMongoError

from backend import db as store
from backend.auth import require_token
from backend.config import load_settings
from backend.history import router as history_router
from backend.schemas import Hostname

from cookie_analyzer.core.engine import analyze_cookie_usage



# --- Make sure Python can import your policy package ---
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # PlainSight/
POLICY_SRC = os.path.join(ROOT, "policy", "src")
if POLICY_SRC not in sys.path:
    sys.path.insert(0, POLICY_SRC)

# Now we can import your pipeline
from pipeline.run_pipeline import run_policy_pipeline  # type: ignore
from pipeline.types import PolicyInput  # type: ignore

logger = logging.getLogger("uvicorn.error")

# Stops the server from starting if a production setting is missing or invalid.
settings = load_settings()

# The interactive docs would be public, so offer them only when login is off.
app = FastAPI(openapi_url=None if settings.api_token else "/openapi.json")

# Which browser origins may read responses. With "*", any website the user visits
# could try. Development accepts any extension, because an unpacked extension's ID
# depends on its folder; production accepts only the configured one.
if settings.allowed_extension_id:
    allowed_origins = {"allow_origins": [f"chrome-extension://{settings.allowed_extension_id}"]}
elif settings.production:
    allowed_origins = {}
else:
    allowed_origins = {"allow_origin_regex": r"chrome-extension://[a-p]{32}"}

# The last one added runs first: CORS must answer preflight requests, which never
# carry a token, before the token check sees them.
app.middleware("http")(require_token)
app.add_middleware(
    CORSMiddleware,
    **allowed_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(history_router)


@app.exception_handler(RequestValidationError)
def invalid_request(request: Request, exc: RequestValidationError):
    # FastAPI's default 422 body repeats the rejected input, which here could be
    # a whole policy page. Return only where the problem is and what it is.
    errors = [{key: e[key] for key in ("type", "loc", "msg")} for e in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": errors})


@app.exception_handler(PyMongoError)
def database_unavailable(request: Request, exc: PyMongoError):
    logger.warning("Database request failed: %s", type(exc).__name__)
    return JSONResponse(status_code=503, content={"detail": "Database unavailable"})


# Limits are far above real pages and cookies; they only stop runaway input.
MAX_POLICY_CHARS = 2_000_000
Label = Annotated[str, Field(max_length=2_000)]
Clicks = Annotated[int, Field(ge=0, le=1_000)]


class PolicyReq(BaseModel):
    url: str = Field(max_length=4_096)
    title: str = Field(default="", max_length=1_000)
    raw_text: str = Field(max_length=MAX_POLICY_CHARS)
    captured_at: Optional[datetime] = None
    save: StrictBool = False  # storing is opt-in, so only a real JSON true counts

    @field_validator("url")
    @classmethod
    def url_is_valid(cls, value: str) -> str:
        store.clean_url(value)
        return value

    @field_validator("raw_text")
    @classmethod
    def text_is_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("raw_text must not be blank")
        return value


class Cookie(BaseModel):
    name: str = Field(max_length=4_096)
    domain: Hostname
    expiry_days: int = Field(ge=0, le=4_000_000)
    secure: bool
    sameSite: str = Field(max_length=50)


class Category(BaseModel):
    label: Label
    description: Label
    prechecked: bool


class ConsentUI(BaseModel):
    accept_clicks: Clicks
    reject_clicks: Clicks
    manage_preferences_visible: bool
    consent_required_to_proceed: bool
    categories: list[Category] = Field(max_length=100)


class CookieReq(BaseModel):
    site_domain: Hostname
    cookies: list[Cookie] = Field(max_length=5_000)
    consent_ui: ConsentUI
    cmp_detected: Label
    save: StrictBool = False


def save_if_requested(requested: bool, write: Callable[[], str]) -> dict[str, Any]:
    """Run `write` only if the user asked to save, and report what happened.

    A storage problem must not cost the user their analysis, so it is logged and
    reported as saved: false. Only the error type is logged, because the message
    could contain the data being saved.
    """
    if not requested:
        return {"saved": False, "record_id": None}
    try:
        return {"saved": True, "record_id": write()}
    except (PyMongoError, ValueError, OverflowError) as exc:
        logger.warning("Analysis was not saved: %s", type(exc).__name__)
        return {"saved": False, "record_id": None}


@app.get("/health")
def health():
    """`ok` means the API is up; analysis works even when the database is down."""
    try:
        store.ping(store.get_db())
        database = "up"
    except PyMongoError:
        database = "down"
    return {"ok": True, "database": database}

@app.post("/policy/analyze")
def analyze(req: PolicyReq):
    inp = PolicyInput(
        url=req.url,
        title=req.title,
        raw_text=req.raw_text,
        captured_at=req.captured_at.isoformat() if req.captured_at else None
    )

    out = run_policy_pipeline(inp)

    saved = save_if_requested(req.save, lambda: store.save_policy_analysis(
        store.get_ready_db(), out, store.hash_policy_text(req.raw_text)
    ))

    return {
        "summary_simple": out.get("summary_simple", ""),
        "key_takeaways": out.get("key_takeaways", []),
        "policy_risk_score": out.get("policy_risk_score", 0),
        "risk_level": out.get("risk_level", "Low"),
        **saved,
    }

@app.post("/cookies/analyze")
def analyze_cookies(req: CookieReq):
    result = analyze_cookie_usage(req)
    saved = save_if_requested(
        req.save, lambda: store.save_cookie_analysis(store.get_ready_db(), result)
    )
    return {**result, **saved}

@app.get("/")
def root():
    return {"status": "PlainSight backend running"}
