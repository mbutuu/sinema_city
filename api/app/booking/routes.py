import uuid

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.booking import claims
from app.config import MAX_SEATS_PER_ORDER, settings
from app.db import engine
from app.ratelimit import limit
from app.security import tokens_match

router = APIRouter(prefix="/api")


class SeatRequest(BaseModel):
    showtime_id: int = Field(gt=0)
    seat_ids: list[int] = Field(min_length=1, max_length=MAX_SEATS_PER_ORDER)


class SeatChange(BaseModel):
    seat_ids: list[int] = Field(min_length=1, max_length=MAX_SEATS_PER_ORDER)


def cookie_name(order_id) -> str:
    return f"sc_order_{str(order_id).replace('-', '')[:12]}"


def hold_json(h: claims.Hold) -> dict:
    return {
        "order_id": str(h.order_id),
        "public_ref": h.public_ref,
        "showtime_id": h.showtime_id,
        "status": h.status,
        "total_kes": h.total_kes,
        "seats": h.seats,
        "hold_expires_at": h.hold_expires_at.isoformat(),
        "seconds_left": h.seconds_left,
    }


def authorize_order(order_id: uuid.UUID, request: Request, x_order_token: str | None) -> None:
    """The order's access token comes from an httpOnly cookie (browser) or a header (API clients)."""
    token = x_order_token or request.cookies.get(cookie_name(order_id))
    with engine.connect() as conn:
        stored = conn.execute(
            text("SELECT access_token_hash FROM orders WHERE id = :o"), {"o": order_id}
        ).scalar_one_or_none()
    # Same 404 for "no such order" and "wrong token": don't reveal which orders exist.
    if stored is None or not token or not tokens_match(token, stored):
        raise HTTPException(404, detail={"code": "not_found", "message": "Booking not found."})


@router.post("/orders", status_code=201, dependencies=[Depends(limit("hold", 20))])
def create_hold(body: SeatRequest, response: Response):
    hold = claims.claim_seats(body.showtime_id, body.seat_ids)
    response.set_cookie(
        cookie_name(hold.order_id),
        hold.access_token,
        max_age=60 * 60 * 24 * 30,
        httponly=True,
        samesite="lax",
        secure=settings.env != "development",
        path="/",
    )
    return hold_json(hold) | {"access_token": hold.access_token}


@router.put("/orders/{order_id}/seats", dependencies=[Depends(limit("hold", 20))])
def change_seats(order_id: uuid.UUID, body: SeatChange, request: Request, x_order_token: str | None = Header(None)):
    authorize_order(order_id, request, x_order_token)
    with engine.connect() as conn:
        sid = conn.execute(text("SELECT showtime_id FROM orders WHERE id = :o"), {"o": order_id}).scalar_one()
    return hold_json(claims.claim_seats(sid, body.seat_ids, order_id=order_id))


@router.get("/orders/{order_id}")
def get_order(order_id: uuid.UUID, request: Request, x_order_token: str | None = Header(None)):
    authorize_order(order_id, request, x_order_token)
    return hold_json(claims.get_hold(order_id))


@router.delete("/orders/{order_id}", status_code=204)
def release(order_id: uuid.UUID, request: Request, x_order_token: str | None = Header(None)):
    authorize_order(order_id, request, x_order_token)
    if not claims.release_hold(order_id):
        raise HTTPException(409, detail={"code": "order_not_changeable", "message": "This booking can no longer be released."})
    return Response(status_code=204)
