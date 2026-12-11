"""Admin login: argon2id password hashes, server-side sessions, an Origin check on every change."""

import logging
from dataclasses import dataclass

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request
from sqlalchemy import text

from app.config import settings
from app.db import engine
from app.security import hash_token, new_token

log = logging.getLogger(__name__)

COOKIE = "sc_admin"
MIN_PASSWORD = 12
_ph = PasswordHasher()  # argon2id with the library's current recommended parameters
_DUMMY = _ph.hash("timing-equaliser-not-a-password")  # verified when the email is unknown


@dataclass(frozen=True)
class Admin:
    id: int
    email: str
    name: str
    role: str  # admin | staff

    def json(self) -> dict:
        return {"id": self.id, "email": self.email, "name": self.name, "role": self.role}


def hash_password(password: str) -> str:
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"Use at least {MIN_PASSWORD} characters.")
    if len(password) > 256:
        raise ValueError("Use 256 characters or fewer.")
    return _ph.hash(password)


def authenticate(email: str, password: str) -> Admin | None:
    email = (email or "").strip().lower()
    with engine.begin() as conn:
        row = conn.execute(
            text("SELECT id, email, name, role::text AS role, password_hash FROM admin_users WHERE email = :e AND active"),
            {"e": email},
        ).mappings().first()
        if row is None:
            try:  # spend the same time as a real check, so response time doesn't reveal which emails exist
                _ph.verify(_DUMMY, password or "x")
            except VerificationError:
                pass
            return None
        try:
            _ph.verify(row["password_hash"], password or "")
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return None
        if _ph.check_needs_rehash(row["password_hash"]):
            conn.execute(text("UPDATE admin_users SET password_hash = :h WHERE id = :i"), {"h": _ph.hash(password), "i": row["id"]})
        conn.execute(text("UPDATE admin_users SET last_login_at = now() WHERE id = :i"), {"i": row["id"]})
    return Admin(row["id"], row["email"], row["name"], row["role"])


def create_session(admin: Admin) -> str:
    token = new_token()
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM admin_sessions WHERE admin_id = :a AND expires_at <= now()"), {"a": admin.id})
        conn.execute(
            text("INSERT INTO admin_sessions (token_hash, admin_id, expires_at) VALUES (:t, :a, now() + make_interval(hours => :h))"),
            {"t": hash_token(token), "a": admin.id, "h": settings.admin_session_hours},
        )
    return token


def end_session(token: str | None) -> None:
    if token:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM admin_sessions WHERE token_hash = :t"), {"t": hash_token(token)})


def session_admin(token: str | None) -> Admin | None:
    if not token or len(token) > 128:
        return None
    with engine.connect() as conn:
        row = conn.execute(
            text(
                """SELECT u.id, u.email, u.name, u.role::text AS role
                     FROM admin_sessions s JOIN admin_users u ON u.id = s.admin_id
                    WHERE s.token_hash = :t AND s.expires_at > now() AND u.active"""
            ),
            {"t": hash_token(token)},
        ).mappings().first()
    return Admin(**row) if row else None


def same_origin(request: Request) -> None:
    """CSRF defence for cookie-authenticated changes: the browser's Origin must be our own site."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    origin = request.headers.get("origin")
    if origin not in settings.admin_origins():
        raise HTTPException(403, detail={"code": "bad_origin", "message": "This request didn't come from the Sinema City admin site."})


def current_admin(request: Request) -> Admin:
    same_origin(request)
    admin = session_admin(request.cookies.get(COOKIE))
    if admin is None:
        raise HTTPException(401, detail={"code": "not_signed_in", "message": "Please sign in."})
    return admin


def require_admin(admin: Admin = Depends(current_admin)) -> Admin:
    """Managers only: films, showtimes, refunds. Staff can sell, check in and look things up."""
    if admin.role != "admin":
        raise HTTPException(403, detail={"code": "forbidden", "message": "Only a manager can do this."})
    return admin
