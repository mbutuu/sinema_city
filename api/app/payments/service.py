"""Payment service: start an STK push, handle callbacks, confirm by status query, late success.

Rules (see docs/PLAN.md section 4):
- Amount always comes from orders.total_kes (server-side). Never from the browser.
- At most one live attempt per order (database index); the same idempotency key returns the
  same attempt, so a double-click or refresh never sends a second prompt.
- A callback is matched by CheckoutRequestID AND MerchantRequestID AND amount, arrives on a
  secret path, and a success is only acted on after a status query confirms it. If the query
  keeps answering "unknown", a matching callback is accepted after 2 unknowns and flagged.
- "Unknown" is never treated as failure.
- Lock order is always: order row, then attempt row (no lock cycles with the claim code).
- Every step writes to the append-only payment_events log, with phone numbers masked.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import uuid
from dataclasses import dataclass

from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError

from app.booking.claims import BookingError, _with_retry, reclaim_order_seats
from app.config import settings
from app.db import engine
from app.payments.provider import Provider, PushResult, QueryResult, attempt_status_for, get_provider
from app.security import hash_token, mask_phone

log = logging.getLogger("payments")

LIVE = ("initiating", "pending", "unknown")
# Live attempts, plus resolved-as-failed attempts that later got a SUCCESS callback (money may have arrived).
NEEDS_QUERY_SQL = """(status IN ('initiating', 'pending', 'unknown')
     OR (callback_result_code = 0 AND status IN ('failed', 'cancelled', 'timed_out')))"""
AMBIGUOUS_GRACE_S = 90  # Daraja docs: wait at least 1 minute for a previous prompt session
QUERY_AFTER_S = 45  # no callback by then: ask
LEASE_S = 30
BACKOFF_S = [15, 30, 60, 120, 300]
GIVE_UP_AFTER = "24 hours"
UNKNOWNS_BEFORE_CALLBACK_ONLY = 2


class PaymentError(BookingError):
    status = 409
    code = "payment_error"


class InvalidPhone(PaymentError):
    status = 422
    code = "invalid_phone"


class InvalidCustomer(PaymentError):
    status = 422
    code = "invalid_customer"


class PhoneRequired(PaymentError):
    code = "phone_required"


class NotPayable(PaymentError):
    code = "not_payable"


class TooManyAttempts(PaymentError):
    code = "too_many_attempts"


class CallbackNotFound(Exception):
    pass


# ----------------------------------------------------------------------------- small helpers


def normalize_phone(raw: str) -> str:
    """Accept 07XX / 01XX / 7XX / +2547XX / 2547XX; return 2547XXXXXXXX or 2541XXXXXXXX."""
    digits = re.sub(r"[\s\-()]", "", raw or "").lstrip("+")
    if re.fullmatch(r"0[17]\d{8}", digits):
        digits = "254" + digits[1:]
    elif re.fullmatch(r"[17]\d{8}", digits):
        digits = "254" + digits
    if not re.fullmatch(r"254[17]\d{8}", digits):
        raise InvalidPhone("Enter a Kenyan M-Pesa number, like 0712 345 678.")
    return digits


def mask_email(email: str | None) -> str:
    if not email or "@" not in email:
        return "-"
    name, domain = email.split("@", 1)
    return f"{name[:1]}***@{domain}"


def ticket_token(order_id) -> str:
    """Unguessable, recomputable from the secret key, stored only as a hash."""
    mac = hmac.new(settings.secret_key.encode(), f"ticket:{order_id}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).decode().rstrip("=")


def _mask_payload(obj):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in ("PhoneNumber", "phone", "phone_e164", "PartyA"):
                out[k] = mask_phone(str(v))
            elif k == "Item" and isinstance(v, list):
                out[k] = [
                    {**i, "Value": mask_phone(str(i.get("Value")))} if i.get("Name") == "PhoneNumber" else i for i in v
                ]
            else:
                out[k] = _mask_payload(v)
        return out
    if isinstance(obj, list):
        return [_mask_payload(v) for v in obj]
    return obj


def log_event(conn: Connection, kind: str, *, attempt_id=None, order_id=None, checkout_id=None, payload=None) -> None:
    conn.execute(
        text(
            "INSERT INTO payment_events (attempt_id, order_id, kind, checkout_request_id, payload) "
            "VALUES (:a, :o, :k, :c, CAST(:p AS jsonb))"
        ),
        {"a": attempt_id, "o": order_id, "k": kind, "c": checkout_id, "p": json.dumps(_mask_payload(payload or {}))},
    )
    log.info("payment event %s order=%s checkout=%s", kind, order_id, checkout_id)


def _alert(conn: Connection, kind: str, message: str, *, order_id=None, attempt_id=None) -> None:
    conn.execute(
        text("INSERT INTO admin_alerts (order_id, attempt_id, kind, message) VALUES (:o, :a, :k, :m)"),
        {"o": order_id, "a": attempt_id, "k": kind, "m": message},
    )
    log.warning("ADMIN ALERT %s: %s", kind, message)


def _email(conn: Connection, order, subject: str, body: str) -> None:
    if not order["email"]:
        return
    conn.execute(
        text("INSERT INTO outbox_emails (order_id, to_email, subject, body) VALUES (:o, :t, :s, :b)"),
        {"o": order["id"], "t": order["email"], "s": subject, "b": body},
    )


def _lock_order(conn: Connection, order_id):
    return conn.execute(
        text(
            """
            SELECT o.*, o.status::text AS status, o.hold_expires_at > now() AS hold_live,
                   st.starts_at, f.title AS film_title, b.name AS branch_name, h.name AS hall_name
              FROM orders o JOIN showtimes st ON st.id = o.showtime_id JOIN films f ON f.id = st.film_id
              JOIN halls h ON h.id = st.hall_id JOIN branches b ON b.id = h.branch_id
             WHERE o.id = :o FOR UPDATE OF o
            """
        ),
        {"o": order_id},
    ).mappings().one()


def _lock_attempt(conn: Connection, attempt_id):
    return conn.execute(
        text("SELECT *, status::text AS status, provider::text AS provider FROM payment_attempts WHERE id = :a FOR UPDATE"),
        {"a": attempt_id},
    ).mappings().one()


def _set_order(conn: Connection, order_id, status: str, **cols) -> None:
    sets = ", ".join(f"{k} = :{k}" for k in cols)
    conn.execute(
        text(f"UPDATE orders SET status = CAST(:st AS order_status){', ' + sets if sets else ''} WHERE id = :o"),
        {"st": status, "o": order_id, **cols},
    )


def _set_attempt(conn: Connection, attempt_id, **cols) -> None:
    parts = []
    for k in cols:
        parts.append(f"{k} = CAST(:{k} AS attempt_status)" if k == "status" else f"{k} = :{k}")
    if cols.get("status") and cols["status"] not in LIVE:
        parts.append("resolved_at = now()")
    conn.execute(text(f"UPDATE payment_attempts SET {', '.join(parts)} WHERE id = :id"), {"id": attempt_id, **cols})


def _cid_lock(conn: Connection, checkout_id: str) -> None:
    """Serialises 'save STK response' and 'callback arrives' for one CheckoutRequestID."""
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:c))"), {"c": checkout_id})


# ----------------------------------------------------------------------------- outcomes


def _issue_ticket(conn: Connection, order) -> None:
    token = ticket_token(order["id"])
    conn.execute(
        text("UPDATE orders SET ticket_token_hash = :h, ticket_issued_at = now() WHERE id = :o"),
        {"h": hash_token(token), "o": order["id"]},
    )
    _email(
        conn,
        order,
        f"Your Sinema City tickets: {order['film_title']}",
        f"Booking {order['public_ref']}: {order['film_title']}, {order['branch_name']} {order['hall_name']}.\n"
        f"Your ticket: {settings.web_base_url}/t/{token}\n\nDemo: no real tickets are sold.",
    )


def _apply_success(conn: Connection, order, attempt, confirmed_via: str, review_reason: str | None = None) -> None:
    oid, aid = order["id"], attempt["id"]
    _set_attempt(
        conn, aid, status="succeeded", result_code=0, confirmed_via=confirmed_via,
        needs_review=bool(review_reason) or attempt["needs_review"],
        review_reason=review_reason or attempt["review_reason"],
    )
    st = order["status"]
    if st == "held":  # success for a live attempt whose order is still held (ambiguous push)
        _set_order(conn, oid, "payment_pending")
        st = "payment_pending"
    if st == "payment_pending":
        _set_order(conn, oid, "paid", needs_review=bool(review_reason) or order["needs_review"])
        _issue_ticket(conn, order)
        log_event(conn, "order_paid", attempt_id=aid, order_id=oid, payload={"confirmed_via": confirmed_via})
        return

    if st in ("expired", "failed"):
        # LATE SUCCESS: money arrived after the seats were released. Reclaim all or none.
        reclaimed = False
        try:
            with conn.begin_nested():
                _set_order(conn, oid, "paid", needs_review=True)
                if not reclaim_order_seats(conn, oid):
                    raise _Rollback
                reclaimed = True
        except _Rollback:
            pass
        if reclaimed:
            _issue_ticket(conn, order)
            log_event(conn, "late_success_reclaimed", attempt_id=aid, order_id=oid)
            _alert(conn, "late_success_reclaimed", f"{order['public_ref']}: payment arrived late; seats were still free and are booked.", order_id=oid, attempt_id=aid)
        else:
            _set_order(conn, oid, "refund_required", needs_review=True, close_reason="late_success_seats_taken")
            _set_attempt(conn, aid, needs_refund=True)
            log_event(conn, "late_success_refund_required", attempt_id=aid, order_id=oid)
            _alert(conn, "refund_required",
                   f"{order['public_ref']}: KES {attempt['amount_kes']} received after the hold ended and the seats are taken. Refund the customer.",
                   order_id=oid, attempt_id=aid)
            _email(conn, order, "We received your payment but could not keep your seats",
                   f"Booking {order['public_ref']}: your M-Pesa payment of KES {attempt['amount_kes']} arrived after your seats "
                   "were released, and someone else has booked them. We will refund the full amount to your M-Pesa.\n\n"
                   "Demo: no real tickets are sold.")
        return

    # Order already paid by another attempt, or already being refunded: this is extra money.
    _set_attempt(conn, aid, needs_refund=True)
    log_event(conn, "extra_payment_refund_required", attempt_id=aid, order_id=oid, payload={"order_status": st})
    _alert(conn, "duplicate_payment",
           f"{order['public_ref']}: a second payment of KES {attempt['amount_kes']} succeeded (order is {st}). Refund it.",
           order_id=oid, attempt_id=aid)


class _Rollback(Exception):
    pass


def _apply_failure(conn: Connection, order, attempt, status: str, code: int | None, desc: str, *, review_reason: str | None = None) -> None:
    oid, aid = order["id"], attempt["id"]
    _set_attempt(conn, aid, status=status, result_code=code, result_desc=desc[:500],
                 needs_review=bool(review_reason) or attempt["needs_review"],
                 review_reason=review_reason or attempt["review_reason"])
    log_event(conn, f"attempt_{status}", attempt_id=aid, order_id=oid, payload={"result_code": code, "desc": desc})
    if order["status"] != "payment_pending":
        return
    tries = conn.execute(text("SELECT count(*) FROM payment_attempts WHERE order_id = :o"), {"o": oid}).scalar_one()
    if order["hold_live"] and tries < settings.max_payment_attempts:
        _set_order(conn, oid, "held")  # seats still held: customer can try again
    else:
        _set_order(conn, oid, "failed", close_reason="payment_failed")


# ----------------------------------------------------------------------------- customer details


def update_customer(order_id, name: str, phone: str, email: str | None) -> None:
    name = (name or "").strip()
    if not 1 <= len(name) <= 80:
        raise InvalidCustomer("Enter your name (up to 80 characters).")
    email = (email or "").strip() or None
    if email and (len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)):
        raise InvalidCustomer("That email address doesn't look right.")
    phone = normalize_phone(phone)

    def txn(conn):
        o = _lock_order(conn, order_id)
        if o["status"] != "held":
            raise NotPayable("Details can't be changed while a payment is in progress.")
        conn.execute(
            text("UPDATE orders SET customer_name = :n, phone_e164 = :p, email = :e WHERE id = :o"),
            {"n": name, "p": phone, "e": email, "o": order_id},
        )

    _with_retry(txn)


# ----------------------------------------------------------------------------- start a payment


@dataclass
class StartResult:
    attempt_id: uuid.UUID
    created: bool  # False: an existing attempt was returned (double-click / refresh / already live)


def start_payment(order_id, idempotency_key: str, provider: Provider | None = None) -> StartResult:
    provider = provider or get_provider()
    if not 8 <= len(idempotency_key or "") <= 64:
        raise PaymentError("Missing idempotency key.")

    def txn1(conn):
        o = _lock_order(conn, order_id)
        same = conn.execute(
            text("SELECT id FROM payment_attempts WHERE order_id = :o AND idempotency_key = :k"),
            {"o": order_id, "k": idempotency_key},
        ).scalar_one_or_none()
        if same:
            return same, False
        live = conn.execute(
            text("SELECT id FROM payment_attempts WHERE order_id = :o AND status IN ('initiating', 'pending', 'unknown')"),
            {"o": order_id},
        ).scalar_one_or_none()
        if live:
            return live, False
        if o["status"] != "held" or not o["hold_live"]:
            raise NotPayable("This booking can't be paid any more. Your seats were released.")
        if not o["phone_e164"]:
            raise PhoneRequired("Enter your M-Pesa number first.")
        tries = conn.execute(text("SELECT count(*) FROM payment_attempts WHERE order_id = :o"), {"o": order_id}).scalar_one()
        if tries >= settings.max_payment_attempts:
            raise TooManyAttempts("Too many payment attempts for this booking. Please start again.")
        aid = conn.execute(
            text(
                """
                INSERT INTO payment_attempts (order_id, provider, idempotency_key, amount_kes, phone_e164, next_query_at)
                VALUES (:o, CAST(:pr AS payment_provider), :k, :amt, :ph, now() + make_interval(secs => :grace))
                RETURNING id
                """
            ),
            {"o": order_id, "pr": provider.name, "k": idempotency_key, "amt": o["total_kes"], "ph": o["phone_e164"],
             "grace": AMBIGUOUS_GRACE_S},
        ).scalar_one()
        log_event(conn, "push_requested", attempt_id=aid, order_id=order_id,
                  payload={"amount_kes": o["total_kes"], "phone": o["phone_e164"]})
        return aid, True

    try:
        aid, created = _with_retry(txn1)
    except IntegrityError:  # lost a race on the unique indexes: the winner's attempt is the answer
        aid, created = _with_retry(txn1)
    if not created:
        return StartResult(aid, False)

    with engine.connect() as conn:
        a = conn.execute(text("SELECT amount_kes, phone_e164 FROM payment_attempts WHERE id = :a"), {"a": aid}).one()
        ref = conn.execute(text("SELECT public_ref FROM orders WHERE id = :o"), {"o": order_id}).scalar_one()
    callback_url = f"{settings.public_base_url}/api/payments/mpesa/callback/{settings.callback_secret}"
    try:
        result = provider.stk_push(amount_kes=a.amount_kes, phone=a.phone_e164, account_ref=ref,
                                   description="Sinema ticket", callback_url=callback_url)
    except Exception as exc:  # noqa: BLE001 - any surprise means we don't know if a prompt went out
        log.exception("stk push raised")
        result = PushResult("ambiguous", message=f"{type(exc).__name__}")

    def txn2(conn):
        o = _lock_order(conn, order_id)
        at = _lock_attempt(conn, aid)
        log_event(conn, "push_response", attempt_id=aid, order_id=order_id, checkout_id=result.checkout_request_id,
                  payload={"kind": result.kind, "code": result.code, "message": result.message,
                           "merchant_request_id": result.merchant_request_id})
        if at["status"] != "initiating":
            return  # already resolved (e.g. by the reconciler after a very slow provider)
        if result.kind == "rejected":
            _set_attempt(conn, aid, status="failed", result_desc=f"push rejected: {result.code} {result.message}"[:500])
            return
        if o["status"] == "held":
            _set_order(conn, order_id, "payment_pending")  # keep the seats while the payment is unresolved
        if result.kind == "ambiguous":
            _set_attempt(conn, aid, status="unknown", review_reason="push_ambiguous")
            return
        _cid_lock(conn, result.checkout_request_id)
        _set_attempt(conn, aid, status="pending", merchant_request_id=result.merchant_request_id,
                     checkout_request_id=result.checkout_request_id)
        conn.execute(text("UPDATE payment_attempts SET next_query_at = now() + make_interval(secs => :s) WHERE id = :a"),
                     {"s": QUERY_AFTER_S, "a": aid})
        # A callback that beat us here was logged as unmatched; apply it now.
        early = conn.execute(
            text("SELECT payload FROM payment_events WHERE kind = 'callback_unmatched' AND checkout_request_id = :c ORDER BY id"),
            {"c": result.checkout_request_id},
        ).scalars().all()
        for body in early:
            _process_callback(conn, order_id, aid, _parse_callback(body), source="early_callback")

    _with_retry(txn2)
    return StartResult(aid, True)


# ----------------------------------------------------------------------------- callbacks


@dataclass
class ParsedCallback:
    merchant_request_id: str
    checkout_request_id: str
    result_code: int
    result_desc: str
    amount: float | None
    receipt: str | None


def _parse_callback(body: dict) -> ParsedCallback:
    cb = body["Body"]["stkCallback"]
    items = {i.get("Name"): i.get("Value") for i in (cb.get("CallbackMetadata") or {}).get("Item", [])}
    return ParsedCallback(
        merchant_request_id=str(cb["MerchantRequestID"]),
        checkout_request_id=str(cb["CheckoutRequestID"]),
        result_code=int(cb["ResultCode"]),
        result_desc=str(cb.get("ResultDesc", ""))[:500],
        amount=float(items["Amount"]) if items.get("Amount") is not None else None,
        receipt=str(items["MpesaReceiptNumber"]) if items.get("MpesaReceiptNumber") else None,
    )


def handle_callback(secret: str, body: dict) -> None:
    if not hmac.compare_digest(secret.encode(), settings.callback_secret.encode()):
        raise CallbackNotFound
    try:
        cb = _parse_callback(body)
    except (KeyError, TypeError, ValueError):
        with engine.begin() as conn:
            log_event(conn, "callback_malformed", payload=body if isinstance(body, dict) else {"raw": str(body)[:2000]})
        return

    def txn(conn):
        _cid_lock(conn, cb.checkout_request_id)
        row = conn.execute(
            text("SELECT id, order_id FROM payment_attempts WHERE checkout_request_id = :c"), {"c": cb.checkout_request_id}
        ).first()
        if row is None:
            log_event(conn, "callback_unmatched", checkout_id=cb.checkout_request_id, payload=body)
            return
        _lock_order(conn, row.order_id)
        log_event(conn, "callback", attempt_id=row.id, order_id=row.order_id, checkout_id=cb.checkout_request_id, payload=body)
        _process_callback(conn, row.order_id, row.id, cb, source="callback")

    _with_retry(txn)


def _process_callback(conn: Connection, order_id, attempt_id, cb: ParsedCallback, *, source: str) -> None:
    order = _lock_order(conn, order_id)
    at = _lock_attempt(conn, attempt_id)
    if at["merchant_request_id"] and cb.merchant_request_id != at["merchant_request_id"]:
        _set_attempt(conn, attempt_id, needs_review=True, review_reason="merchant_request_id_mismatch")
        _alert(conn, "callback_mismatch", f"{order['public_ref']}: callback MerchantRequestID does not match.", order_id=order_id, attempt_id=attempt_id)
        return

    if at["callback_at"] is not None and (at["callback_result_code"] == cb.result_code or cb.result_code != 0):
        log_event(conn, "callback_ignored_duplicate", attempt_id=attempt_id, order_id=order_id,
                  checkout_id=cb.checkout_request_id, payload={"result_code": cb.result_code, "source": source})
        return

    if cb.result_code == 0:
        amount_ok = cb.amount is not None and cb.amount == float(at["amount_kes"])
        try:
            with conn.begin_nested():
                conn.execute(
                    text("""UPDATE payment_attempts SET callback_result_code = 0, callback_amount_kes = :amt,
                            callback_at = now(), mpesa_receipt = coalesce(mpesa_receipt, :rc), next_query_at = now()
                            WHERE id = :a"""),
                    {"amt": int(cb.amount) if cb.amount is not None and cb.amount == int(cb.amount) else -1,
                     "rc": cb.receipt, "a": attempt_id},
                )
        except IntegrityError:  # this receipt is already on another attempt: never count it twice
            _set_attempt(conn, attempt_id, needs_review=True, review_reason="duplicate_receipt")
            _alert(conn, "duplicate_receipt", f"{order['public_ref']}: receipt {cb.receipt} already used.", order_id=order_id, attempt_id=attempt_id)
            return
        if not amount_ok:
            _set_attempt(conn, attempt_id, needs_review=True, review_reason="amount_mismatch")
            _alert(conn, "amount_mismatch",
                   f"{order['public_ref']}: callback amount {cb.amount} does not match KES {at['amount_kes']}. Not marked paid.",
                   order_id=order_id, attempt_id=attempt_id)
            if at["status"] in LIVE:
                _set_attempt(conn, attempt_id, status="unknown", next_query_at=None)  # stop: a human decides
        elif at["status"] not in LIVE:
            _set_attempt(conn, attempt_id, needs_review=True, review_reason="success_after_failure")
            _alert(conn, "success_after_failure",
                   f"{order['public_ref']}: success callback for an attempt recorded as {at['status']}; confirming with M-Pesa.",
                   order_id=order_id, attempt_id=attempt_id)
        # Success is confirmed by a status query (reconciler, or inline when the customer polls).
        return

    # Failure callback (matched on secret path + both IDs). Only acts on a live attempt.
    conn.execute(
        text("UPDATE payment_attempts SET callback_result_code = :r, callback_at = now() WHERE id = :a"),
        {"r": cb.result_code, "a": attempt_id},
    )
    if at["status"] in LIVE:
        _apply_failure(conn, order, at, attempt_status_for(cb.result_code), cb.result_code, cb.result_desc)
    else:
        log_event(conn, "callback_ignored_resolved", attempt_id=attempt_id, order_id=order_id,
                  checkout_id=cb.checkout_request_id, payload={"result_code": cb.result_code, "attempt": at["status"]})


# ----------------------------------------------------------------------------- confirmation / reconciliation


def reconcile_attempt(attempt_id, provider: Provider | None = None) -> None:
    """Confirm or resolve one live attempt by asking the provider. Safe to call from anywhere,
    any number of times: a short lease on next_query_at stops two callers querying at once."""
    provider = provider or get_provider()

    def lease(conn):
        oid = conn.execute(text("SELECT order_id FROM payment_attempts WHERE id = :a"), {"a": attempt_id}).scalar_one()
        _lock_order(conn, oid)
        at = conn.execute(
            text("""SELECT *, status::text AS status, created_at < now() - make_interval(secs => :g) AS past_grace,
                           created_at < now() - CAST(:give_up AS interval) AS past_give_up
                      FROM payment_attempts WHERE id = :a AND """ + NEEDS_QUERY_SQL + """
                       AND next_query_at <= now() FOR UPDATE"""),
            {"a": attempt_id, "g": AMBIGUOUS_GRACE_S, "give_up": GIVE_UP_AFTER},
        ).mappings().first()
        if at is None:
            return None
        if at["checkout_request_id"] is None:
            if at["past_grace"]:  # no IDs: nothing to query. Free the customer to retry; keep it for review.
                order = _lock_order(conn, oid)
                _apply_failure(conn, order, at, "failed", None, "no usable response from M-Pesa",
                               review_reason="push_ambiguous_no_ids")
            return None
        if at["past_give_up"]:
            _set_attempt(conn, attempt_id, next_query_at=None, needs_review=True, review_reason="gave_up_querying")
            _alert(conn, "payment_unresolved", f"Attempt {attempt_id}: still unknown after {GIVE_UP_AFTER}.", order_id=oid, attempt_id=attempt_id)
            return None
        conn.execute(
            text("UPDATE payment_attempts SET next_query_at = now() + make_interval(secs => :l), query_count = query_count + 1 WHERE id = :a"),
            {"l": LEASE_S, "a": attempt_id},
        )
        return at["checkout_request_id"]

    cid = _with_retry(lease)
    if cid is None:
        return
    try:
        q = provider.query(cid)
    except Exception as exc:  # noqa: BLE001 - a failed query is "unknown", never "failed"
        log.warning("status query raised %s", type(exc).__name__)
        q = QueryResult("unknown", description=f"query error: {type(exc).__name__}")

    def apply(conn):
        oid = conn.execute(text("SELECT order_id FROM payment_attempts WHERE id = :a"), {"a": attempt_id}).scalar_one()
        order = _lock_order(conn, oid)
        at = _lock_attempt(conn, attempt_id)
        log_event(conn, "status_query", attempt_id=attempt_id, order_id=oid, checkout_id=cid,
                  payload={"kind": q.kind, "result_code": q.result_code, "desc": q.description})
        late = at["status"] not in LIVE  # resolved as failed, then a success callback arrived
        if late and not (at["callback_result_code"] == 0 and at["status"] != "succeeded"):
            return
        amount_mismatch = at["callback_amount_kes"] is not None and at["callback_amount_kes"] != at["amount_kes"]
        if q.kind == "final" and q.result_code == 0:
            if amount_mismatch:
                return  # a person decides (alert already raised)
            _apply_success(conn, order, at, "query")
        elif q.kind == "final":
            if late:  # M-Pesa confirms it did fail: the success callback was wrong
                _set_attempt(conn, attempt_id, next_query_at=None, needs_review=True, review_reason="success_callback_contradicted")
            else:
                _apply_failure(conn, order, at, attempt_status_for(q.result_code), q.result_code, q.description)
        else:
            n = at["unknown_count"] + 1
            if at["callback_result_code"] == 0 and not amount_mismatch and n >= UNKNOWNS_BEFORE_CALLBACK_ONLY:
                _apply_success(conn, order, at, "callback_only", review_reason="confirmed_by_callback_only")
                return
            backoff = BACKOFF_S[min(n - 1, len(BACKOFF_S) - 1)]
            if late:
                _set_attempt(conn, attempt_id, unknown_count=n)
            else:
                _set_attempt(conn, attempt_id, status="unknown", unknown_count=n)
            conn.execute(text("UPDATE payment_attempts SET next_query_at = now() + make_interval(secs => :s) WHERE id = :a"),
                         {"s": 5 if at["callback_result_code"] == 0 else backoff, "a": attempt_id})

    _with_retry(apply)


def reconcile_due(provider: Provider | None = None, limit: int = 50) -> int:
    with engine.connect() as conn:
        ids = conn.execute(
            text("SELECT id FROM payment_attempts WHERE " + NEEDS_QUERY_SQL +
                 " AND next_query_at <= now() ORDER BY next_query_at LIMIT :n"),
            {"n": limit},
        ).scalars().all()
    for aid in ids:
        try:
            reconcile_attempt(aid, provider)
        except Exception:  # noqa: BLE001 - one bad attempt must not stop the others
            log.exception("reconcile failed for %s", aid)
    return len(ids)


def apply_unmatched_callbacks() -> int:
    """Safety net: callbacks logged as unmatched whose attempt now exists and hasn't seen one."""
    with engine.connect() as conn:
        rows = conn.execute(
            text("""SELECT DISTINCT ON (e.checkout_request_id) e.payload
                      FROM payment_events e JOIN payment_attempts a ON a.checkout_request_id = e.checkout_request_id
                     WHERE e.kind = 'callback_unmatched' AND a.callback_at IS NULL
                       AND a.status IN ('initiating', 'pending', 'unknown')
                       AND e.received_at > now() - interval '1 day'
                     ORDER BY e.checkout_request_id, e.id"""),
        ).scalars().all()
    for body in rows:
        cb = _parse_callback(body)

        def txn(conn, cb=cb):
            _cid_lock(conn, cb.checkout_request_id)
            row = conn.execute(text("SELECT id, order_id FROM payment_attempts WHERE checkout_request_id = :c"),
                               {"c": cb.checkout_request_id}).first()
            _process_callback(conn, row.order_id, row.id, cb, source="unmatched_sweep")

        _with_retry(txn)
    return len(rows)


def send_outbox(limit: int = 50) -> int:
    """Development: 'send' emails by logging them. A real SMTP sender would go here."""
    with engine.begin() as conn:
        rows = conn.execute(
            text("SELECT id, to_email, subject, body FROM outbox_emails WHERE sent_at IS NULL ORDER BY id LIMIT :n FOR UPDATE SKIP LOCKED"),
            {"n": limit},
        ).all()
        for r in rows:
            log.info("EMAIL to %s | %s\n%s", mask_email(r.to_email), r.subject, r.body)
            conn.execute(text("UPDATE outbox_emails SET sent_at = now() WHERE id = :i"), {"i": r.id})
    return len(rows)
