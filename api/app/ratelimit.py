"""Fixed-window rate limiter stored in Postgres (no Redis): one upsert per request."""

import random

from fastapi import HTTPException, Request
from sqlalchemy import text

from app.config import settings
from app.db import engine

TRUSTED_PROXIES = {"127.0.0.1", "::1"}  # the Next.js server forwards X-Forwarded-For


def client_ip(request: Request) -> str:
    host = request.client.host if request.client else "unknown"
    fwd = request.headers.get("x-forwarded-for")
    if fwd and host in TRUSTED_PROXIES:
        return fwd.split(",")[0].strip()
    return host


def hit(key: str, limit: int, window_seconds: int) -> None:
    if not settings.rate_limits:
        return
    with engine.begin() as conn:
        count = conn.execute(
            text(
                """
                INSERT INTO rate_limits (key, window_start, count)
                VALUES (:k, date_bin(make_interval(secs => :w), now(), TIMESTAMPTZ 'epoch'), 1)
                ON CONFLICT (key, window_start) DO UPDATE SET count = rate_limits.count + 1
                RETURNING count
                """
            ),
            {"k": key, "w": window_seconds},
        ).scalar_one()
        if random.random() < 0.01:  # occasional cleanup of old windows
            conn.execute(text("DELETE FROM rate_limits WHERE window_start < now() - interval '1 hour'"))
    if count > limit:
        raise HTTPException(
            status_code=429,
            detail={"code": "rate_limited", "message": "Too many tries. Wait a minute and try again."},
            headers={"Retry-After": str(window_seconds)},
        )


def refuse_if_over(key: str, limit: int, window_seconds: int, message: str) -> None:
    """Refuse without counting this request: for limits that only count failures (see record_failure)."""
    if not settings.rate_limits:
        return
    with engine.connect() as conn:
        count = conn.execute(
            text("""SELECT count FROM rate_limits
                     WHERE key = :k AND window_start = date_bin(make_interval(secs => :w), now(), TIMESTAMPTZ 'epoch')"""),
            {"k": key, "w": window_seconds},
        ).scalar_one_or_none() or 0
    if count >= limit:
        raise HTTPException(status_code=429, detail={"code": "rate_limited", "message": message}, headers={"Retry-After": str(window_seconds)})


def record_failure(key: str, window_seconds: int) -> None:
    if not settings.rate_limits:
        return
    with engine.begin() as conn:
        conn.execute(
            text("""INSERT INTO rate_limits (key, window_start, count)
                    VALUES (:k, date_bin(make_interval(secs => :w), now(), TIMESTAMPTZ 'epoch'), 1)
                    ON CONFLICT (key, window_start) DO UPDATE SET count = rate_limits.count + 1"""),
            {"k": key, "w": window_seconds},
        )


def limit(name: str, per_window: int, window_seconds: int = 60):
    def dep(request: Request) -> None:
        hit(f"{name}:{client_ip(request)}", per_window, window_seconds)

    return dep
