"""Simple session auth for admin panel (Part 6).

Single admin user from .env. JWT stored in httpOnly cookie for XSS protection.
"""
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from fastapi import Cookie, HTTPException

from app.config.settings import settings
from app.utils.logging_config import logger

COOKIE_NAME = "session_token"
TOKEN_TTL_HOURS = 12
ALGORITHM = "HS256"


def authenticate(username: str, password: str) -> bool:
    """Constant-time comparison to avoid timing attacks."""
    if not settings.admin_username or not settings.admin_password:
        raise ValueError(
            "Admin login is not configured - set ADMIN_USERNAME and "
            "ADMIN_PASSWORD in .env"
        )
    username_ok = secrets.compare_digest(username, settings.admin_username)
    password_ok = secrets.compare_digest(password, settings.admin_password)
    return username_ok and password_ok


def create_session_token(username: str) -> str:
    if not settings.session_secret_key:
        raise ValueError(
            "SESSION_SECRET_KEY not set in .env. Generate with: "
            'python -c "import secrets; print(secrets.token_hex(32))"'
        )
    payload = {
        "sub": username,
        "exp": datetime.now(timezone.utc) + timedelta(hours=TOKEN_TTL_HOURS),
    }
    return jwt.encode(payload, settings.session_secret_key, algorithm=ALGORITHM)


def verify_session_token(token: str) -> str:
    """Return username if valid, else raise 401 (expired/tampered/malformed)."""
    try:
        payload = jwt.decode(token, settings.session_secret_key, algorithms=[ALGORITHM])
        return payload["sub"]
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Session expired - please log in again")
    except jwt.InvalidTokenError as e:
        logger.warning(f"Rejected invalid session token: {str(e)}")
        raise HTTPException(status_code=401, detail="Invalid session")


def require_auth(session_token: Optional[str] = Cookie(default=None, alias=COOKIE_NAME)) -> str:
    """FastAPI dependency: returns username if logged in, else raises 401."""
    if not session_token:
        raise HTTPException(status_code=401, detail="Not logged in")
    return verify_session_token(session_token)