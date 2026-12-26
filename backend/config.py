"""Backend settings, read from environment variables or the project's .env file."""
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

# Loaded once on import, so every setting (including OPENROUTER_API_KEY) is
# available from startup. Real environment variables take precedence over .env.
load_dotenv(Path(__file__).resolve().parent.parent / ".env")


@dataclass(frozen=True)
class Settings:
    # repr=False: the URI can contain a password, so keep it out of logs.
    mongo_uri: str = field(repr=False)
    mongo_db_name: str
    mongo_timeout_ms: int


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
    )
