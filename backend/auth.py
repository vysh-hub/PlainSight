"""Single-owner access control: one shared token protects the whole API."""
import secrets

from fastapi import Request
from fastapi.responses import JSONResponse

from backend.config import load_settings

PUBLIC_PATHS = {"/", "/health"}


def is_authorized(header: str) -> bool:
    token = load_settings().api_token
    if token is None:
        return True  # development only: load_settings() rejects this in production
    scheme, _, given = header.partition(" ")
    # compare_digest takes the same time wherever the first wrong character is.
    return scheme.lower() == "bearer" and secrets.compare_digest(
        given.strip().encode(), token.encode()
    )


async def require_token(request: Request, call_next):
    """Reject before the body is read. New routes are protected automatically."""
    if request.scope["path"] in PUBLIC_PATHS or is_authorized(
        request.headers.get("authorization", "")
    ):
        return await call_next(request)
    return JSONResponse(
        status_code=401,
        content={"detail": "Missing or invalid API token"},
        headers={"WWW-Authenticate": "Bearer"},
    )
