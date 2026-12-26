"""Backend settings, read from environment variables or the project's .env file."""
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

# Loaded once on import, so every setting (including OPENROUTER_API_KEY) is
# available from startup. Real environment variables take precedence over .env.
load_dotenv(Path(__file__).resolve().parent.parent / ".env")


MIN_TOKEN_LENGTH = 32


@dataclass(frozen=True)
class Settings:
    # repr=False: these hold secrets, so keep them out of logs.
    mongo_uri: str = field(repr=False)
    api_token: Optional[str] = field(repr=False)  # None: no login, development only
    allowed_extension_id: Optional[str]
    mongo_db_name: str
    mongo_timeout_ms: int
    production: bool


def _is_production() -> bool:
    mode = os.getenv("PLAINSIGHT_ENV") or "development"
    if mode not in {"development", "production"}:
        raise ValueError("PLAINSIGHT_ENV must be development or production")
    # Render sets RENDER itself, so forgetting PLAINSIGHT_ENV there is still safe.
    return mode == "production" or bool(os.getenv("RENDER"))


def _load_api_token() -> Optional[str]:
    # Error messages must never include the token.
    token = (os.getenv("PLAINSIGHT_API_TOKEN") or "").strip()
    if _is_production() and len(token) < MIN_TOKEN_LENGTH:
        raise ValueError(
            f"PLAINSIGHT_API_TOKEN must be set to at least {MIN_TOKEN_LENGTH} characters in production"
        )
    return token or None


def _load_extension_id() -> Optional[str]:
    extension_id = (os.getenv("ALLOWED_EXTENSION_ID") or "").strip()
    if extension_id and not re.fullmatch(r"[a-p]{32}", extension_id):
        raise ValueError("ALLOWED_EXTENSION_ID must be the 32-letter ID from chrome://extensions")
    return extension_id or None


def load_settings() -> Settings:
    raw_timeout = os.getenv("MONGO_TIMEOUT_MS") or "3000"
    try:
        timeout_ms = int(raw_timeout)
    except ValueError:
        timeout_ms = 0
    if timeout_ms <= 0:
        raise ValueError("MONGO_TIMEOUT_MS must be a positive whole number")

    return Settings(
        mongo_uri=os.getenv("MONGO_URI") or "mongodb://localhost:27017",
        mongo_db_name=os.getenv("MONGO_DB_NAME") or "Polocies_tracker",
        mongo_timeout_ms=timeout_ms,
        production=_is_production(),
        api_token=_load_api_token(),
        allowed_extension_id=_load_extension_id(),
    )
