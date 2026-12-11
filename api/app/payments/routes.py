import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.booking.claims import get_hold
from app.booking.routes import authorize_order, hold_json
from app.config import settings
from app.db import engine
from app.payments import service
from app.payments.provider import get_provider
from app.ratelimit import client_ip, hit
from app.security import hash_token

router = APIRouter(prefix="/api")

# Plain-language messages the UI can show as they are. Codes are stable; wording can change.
MESSAGES = {
    "none": "Enter your M-Pesa number and tap Pay.",
    "initiating": "Sending the payment request to M-Pesa…",
    "pending": "Check your phone. Enter your M-Pesa PIN to pay KES {amount}. This page updates by itself.",
    "confirming": "M-Pesa says you paid. Confirming the payment…",
    "unknown": "We're still waiting for M-Pesa to confirm. Please don't pay again: your seats are kept while we check.",
    "push_ambiguous": "We couldn't confirm the M-Pesa request reached your phone. If a prompt appears, complete it. Otherwise you can try again in about a minute.",
    "cancelled": "You cancelled the M-Pesa request. Nothing was charged. You can try again.",
    "timed_out": "The M-Pesa request timed out before a PIN was entered. Nothing was charged. You can try again.",
    "insufficient": "M-Pesa says the balance is too low. Nothing was charged.",
    "subscriber_locked": "There's already an M-Pesa request open on this phone. Wait a minute, then try again.",
    "failed": "M-Pesa could not complete the payment. Nothing was charged.",
    "paid": "Paid. Your tickets are ready.",
    "refund_required": "We received your payment of KES {amount}, but your seats were released before it arrived and someone else booked them. We'll refund KES {amount} to your M-Pesa.",
    "expired": "Your seats were released because the time ran out.",
}


class CustomerIn(BaseModel):
    name: str = Field(max_length=80)
    phone: str = Field(max_length=20)
    email: str | None = Field(default=None, max_length=254)


class PayIn(BaseModel):
    idempotency_key: str = Field(min_length=8, max_length=64)


def payment_state(order_id) -> dict:
    with engine.connect() as conn:
        a = conn.execute(
            text("""SELECT id, status::text AS status, result_code, result_desc, review_reason, callback_result_code,
                           amount_kes, next_query_at <= now() AS due
                      FROM payment_attempts WHERE order_id = :o ORDER BY created_at DESC LIMIT 1"""),
            {"o": order_id},
        ).mappings().first()
        n = conn.execute(text("SELECT count(*) FROM payment_attempts WHERE order_id = :o"), {"o": order_id}).scalar_one()
    if a and a["due"] and (a["status"] in service.LIVE or a["callback_result_code"] == 0):
        service.reconcile_attempt(a["id"])  # inline: the customer gets an answer without waiting for the job
        return payment_state(order_id)

    hold = get_hold(order_id)
    code = "none"
    if hold.status == "paid":
        code = "paid"
    elif hold.status == "refund_required":
        code = "refund_required"
    elif a:
        st = a["status"]
        if st == "pending":
            code = "confirming" if a["callback_result_code"] == 0 else "pending"
        elif st == "unknown":
            code = "push_ambiguous" if a["review_reason"] == "push_ambiguous" else "unknown"
        elif st in ("initiating", "cancelled", "timed_out"):
            code = st
        elif st == "failed":
            desc = a["result_desc"] or ""
            code = "subscriber_locked" if "500.001.1001" in desc else "insufficient" if a["result_code"] == 1 else "failed"
    if hold.status in ("expired", "failed") and code not in ("unknown", "push_ambiguous"):
        code = "expired"
    out = hold_json(hold) | {
        "payment": {
            "code": code,
            "message": MESSAGES[code].format(amount=f"{hold.total_kes:,}"),
            "attempts_used": n,
            "attempts_left": max(0, settings.max_payment_attempts - n),
            "can_pay": hold.status == "held" and hold.seconds_left > 0 and n < settings.max_payment_attempts
            and (a is None or a["status"] not in service.LIVE),
        }
    }
    if hold.status == "paid":
        out["ticket_url"] = f"/t/{service.ticket_token(order_id)}"
    return out


@router.patch("/orders/{order_id}/customer")
def set_customer(order_id: uuid.UUID, body: CustomerIn, request: Request, x_order_token: str | None = Header(None)):
    authorize_order(order_id, request, x_order_token)
    service.update_customer(order_id, body.name, body.phone, body.email)
    return {"ok": True}


@router.post("/orders/{order_id}/payments", status_code=202)
def pay(order_id: uuid.UUID, body: PayIn, request: Request, x_order_token: str | None = Header(None)):
    authorize_order(order_id, request, x_order_token)
    hit(f"pay-ip:{client_ip(request)}", 10, 60)
    hit(f"pay-order:{order_id}", 6, 60)
    res = service.start_payment(order_id, body.idempotency_key)
    return payment_state(order_id) | {"attempt_id": str(res.attempt_id), "created": res.created}


@router.get("/orders/{order_id}/payment")
def payment_status(order_id: uuid.UUID, request: Request, x_order_token: str | None = Header(None)):
    authorize_order(order_id, request, x_order_token)
    return payment_state(order_id)


@router.post("/payments/mpesa/callback/{secret}")
async def mpesa_callback(secret: str, request: Request):
    try:
        body = await request.json()
    except ValueError:
        body = {"raw": (await request.body())[:2000].decode(errors="replace")}
    try:
        from starlette.concurrency import run_in_threadpool

        await run_in_threadpool(service.handle_callback, secret, body)
    except service.CallbackNotFound:
        raise HTTPException(404)
    # Always acknowledge quickly: Safaricom retries slow or failed callbacks.
    return {"ResultCode": 0, "ResultDesc": "Accepted"}


@router.get("/tickets/{token}")
def ticket(token: str):
    if not 20 <= len(token) <= 64:
        raise HTTPException(404, detail={"code": "not_found", "message": "Ticket not found."})
    with engine.connect() as conn:
        t = conn.execute(
            text("""SELECT o.public_ref, o.status::text AS status, o.customer_name, o.total_kes, o.checked_in_at,
                           st.starts_at, f.title, f.age_rating, f.runtime_min, f.poster_path, b.name AS branch, h.name AS hall,
                           array_agg(s.row_label || s.number ORDER BY s.row_label, s.number) AS seats
                      FROM orders o JOIN showtimes st ON st.id = o.showtime_id JOIN films f ON f.id = st.film_id
                      JOIN halls h ON h.id = st.hall_id JOIN branches b ON b.id = h.branch_id
                      JOIN order_seats os ON os.order_id = o.id JOIN seats s ON s.id = os.seat_id
                     WHERE o.ticket_token_hash = :h
                     GROUP BY o.id, st.id, f.id, b.id, h.id"""),
            {"h": hash_token(token)},
        ).mappings().first()
    if t is None:
        raise HTTPException(404, detail={"code": "not_found", "message": "Ticket not found."})
    return dict(t) | {"valid": t["status"] == "paid", "qr_payload": f"SC1:{token}"}


# --------------------------------------------------------------------------- development only
dev = APIRouter(prefix="/api/dev")


class MockDeliver(BaseModel):
    times: int = Field(default=1, ge=1, le=3)


@dev.post("/mock-mpesa/{checkout_id}/deliver")
def mock_deliver(checkout_id: str, body: MockDeliver):
    """Make the mock 'phone' answer now and POST its callback(s), as Safaricom would."""
    if settings.env != "development" or settings.payment_provider != "mock":
        raise HTTPException(404)
    provider = get_provider()
    cb = provider.resolve(checkout_id)
    if cb is None:
        raise HTTPException(404, detail={"code": "not_found", "message": "No such mock payment, or it never calls back."})
    for _ in range(body.times):
        service.handle_callback(settings.callback_secret, cb)
    return {"delivered": body.times}
