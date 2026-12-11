"""Box office sales, check-in, refunds, the review queue and the personal-data wipe.

Every change here writes an admin_actions row (append-only) naming who did it.
"""

import json
import logging
import re
import uuid
from zoneinfo import ZoneInfo
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.admin.auth import Admin
from app.booking.claims import BookingError, Hold, _with_retry, claim_seats
from app.config import settings
from app.db import engine
from app.payments import service as pay
from app.security import hash_token, new_token

log = logging.getLogger(__name__)

CHECKIN_OPENS_BEFORE_MIN = 180  # doors: from 3 hours before the start until the film ends


class AdminError(BookingError):
    status = 409
    code = "admin_error"


class NotFound(AdminError):
    status = 404
    code = "not_found"


def record(conn: Connection, admin: Admin, action: str, order_id=None, **detail) -> None:
    conn.execute(
        text("INSERT INTO admin_actions (admin_id, action, order_id, detail) VALUES (:a, :k, :o, CAST(:d AS jsonb))"),
        {"a": admin.id, "k": action, "o": order_id, "d": json.dumps(detail, default=str)},
    )


# ----------------------------------------------------------------------------- box office


def box_office_hold(admin: Admin, showtime_id: int, seat_ids: list[int], order_id: uuid.UUID | None = None) -> Hold:
    """Same claim function as the website: the database decides who gets a seat."""
    if order_id is not None:
        with engine.connect() as conn:
            ch = conn.execute(text("SELECT channel::text FROM orders WHERE id = :o"), {"o": order_id}).scalar_one_or_none()
        if ch != "box_office":
            raise NotFound("Box office sale not found.")
    hold = claim_seats(showtime_id, seat_ids, order_id=order_id, channel="box_office")
    with engine.begin() as conn:
        conn.execute(text("UPDATE orders SET sold_by = :a WHERE id = :o AND sold_by IS NULL"), {"a": admin.id, "o": hold.order_id})
        record(conn, admin, "box_office_hold", hold.order_id, seats=[s["label"] for s in hold.seats])
    return hold


@dataclass
class CashResult:
    already_paid: bool
    change_kes: int
    ticket_token: str


def box_office_cash(admin: Admin, order_id: uuid.UUID, received_kes: int, customer_name: str | None = None) -> CashResult:
    """Record cash and issue the ticket in one transaction. Repeating the call (a double tap) is harmless."""
    if not 0 < received_kes <= 1_000_000:
        raise AdminError("Enter the cash received in shillings.")
    name = (customer_name or "").strip() or None
    if name and len(name) > 80:
        raise AdminError("Use 80 characters or fewer for the name.")

    def txn(conn: Connection) -> CashResult:
        o = pay._lock_order(conn, order_id)
        if o["channel"] != "box_office":
            raise NotFound("Box office sale not found.")
        cash_paid = conn.execute(
            text("SELECT 1 FROM payment_attempts WHERE order_id = :o AND provider = 'cash'"), {"o": order_id}
        ).first()
        if o["status"] == "paid" and cash_paid:
            return CashResult(True, 0, pay.ticket_token(order_id))
        if o["status"] != "held":
            raise AdminError(
                "This sale is waiting for M-Pesa. Wait for the result before taking cash."
                if o["status"] == "payment_pending"
                else "These seats are no longer held. Pick the seats again."
            )
        if not o["hold_live"]:
            raise AdminError("The hold ran out. Pick the seats again.")
        if received_kes < o["total_kes"]:
            raise AdminError(f"KES {received_kes:,} is less than the total of KES {o['total_kes']:,}.")
        conn.execute(
            text(
                """INSERT INTO payment_attempts (order_id, provider, idempotency_key, amount_kes, status, confirmed_via, staff_id, resolved_at)
                   VALUES (:o, 'cash', :k, :amt, 'succeeded', 'cash', :s, now())"""
            ),
            {"o": order_id, "k": f"cash-{new_token()[:24]}", "amt": o["total_kes"], "s": admin.id},
        )
        if name:
            conn.execute(text("UPDATE orders SET customer_name = :n WHERE id = :o"), {"n": name, "o": order_id})
        pay._set_order(conn, order_id, "paid")
        pay._issue_ticket(conn, o)
        pay.log_event(conn, "cash_received", order_id=order_id, payload={"amount_kes": o["total_kes"], "staff_id": admin.id})
        change = received_kes - o["total_kes"]
        record(conn, admin, "box_office_cash", order_id, total_kes=o["total_kes"], received_kes=received_kes, change_kes=change)
        return CashResult(False, change, pay.ticket_token(order_id))

    return _with_retry(txn)


def box_office_release(admin: Admin, order_id: uuid.UUID) -> None:
    with engine.begin() as conn:
        n = conn.execute(
            text("UPDATE orders SET status = 'expired', close_reason = 'released_at_box_office' WHERE id = :o AND channel = 'box_office' AND status = 'held'"),
            {"o": order_id},
        ).rowcount
        if n:
            record(conn, admin, "box_office_release", order_id)


# ----------------------------------------------------------------------------- check-in

REF = re.compile(r"^SC-[0-9A-HJKMNP-TV-Z]{6}$")
ORDER_SQL = """
SELECT o.id, o.public_ref, o.status::text AS status, o.checked_in_at, o.customer_name,
       st.starts_at, st.ends_at, f.title, b.slug AS branch_slug, b.name AS branch, h.name AS hall,
       u.name AS checked_in_by_name,
       (SELECT array_agg(s.row_label || s.number ORDER BY s.row_label, s.number)
          FROM order_seats os JOIN seats s ON s.id = os.seat_id WHERE os.order_id = o.id) AS seats,
       now() < st.starts_at - make_interval(mins => :opens) AS too_early,
       now() > st.ends_at AS too_late
  FROM orders o JOIN showtimes st ON st.id = o.showtime_id JOIN films f ON f.id = st.film_id
  JOIN halls h ON h.id = st.hall_id JOIN branches b ON b.id = h.branch_id
  LEFT JOIN admin_users u ON u.id = o.checked_in_by
"""


def _find_ticket(conn: Connection, code: str):
    code = (code or "").strip()
    if code.startswith("SC1:") and 20 <= len(code) - 4 <= 64:
        where, arg = "o.ticket_token_hash = :k", hash_token(code[4:])
    elif REF.match(code.upper()):
        where, arg = "lower(o.public_ref) = lower(:k)", code.upper()  # typed in when a QR won't scan
    else:
        return None
    return conn.execute(text(ORDER_SQL + f" WHERE {where}"), {"k": arg, "opens": CHECKIN_OPENS_BEFORE_MIN}).mappings().first()


def _ticket_json(t) -> dict:
    first = (t["customer_name"] or "").split(" ")[0] or None
    return {
        "public_ref": t["public_ref"], "film": t["title"], "starts_at": t["starts_at"].isoformat(),
        "branch": t["branch"], "hall": t["hall"], "seats": t["seats"] or [], "first_name": first,
    }


def check_in(admin: Admin, code: str, branch_slug: str | None, override: bool = False) -> dict:
    """One scan admits the whole booking, once. A second scan says when and by whom it was admitted.

    The admit is a single conditional UPDATE, so two scanners racing on the same ticket can't both
    admit it; the database trigger also refuses to change checked_in_at once set.
    """
    with engine.begin() as conn:
        t = _find_ticket(conn, code)
        if t is None:
            return {"result": "not_found", "message": "Not a Sinema City ticket, or the booking doesn't exist."}
        info = _ticket_json(t)
        if t["status"] != "paid":
            why = {"refund_required": "is being refunded", "refunded": "was refunded"}.get(t["status"], "isn't paid")
            return {"result": "not_valid", "message": f"Don't admit: booking {t['public_ref']} {why}.", "ticket": info}
        if t["checked_in_at"]:
            return _already(t, info)
        problems = []
        if branch_slug and t["branch_slug"] != branch_slug:
            problems.append(("wrong_branch", f"This ticket is for {t['branch']}, not this cinema."))
        if t["too_early"] or t["too_late"]:
            problems.append(("wrong_time", "This ticket is for a different show time."))
        if problems and not override:
            code_, msg = problems[0]
            return {"result": code_, "message": msg + " Check the date and time with the customer.", "ticket": info, "can_override": True}
        row = conn.execute(
            text(
                """UPDATE orders SET checked_in_at = now(), checked_in_by = :a
                    WHERE id = :o AND status = 'paid' AND checked_in_at IS NULL
                RETURNING checked_in_at"""
            ),
            {"a": admin.id, "o": t["id"]},
        ).first()
        if row is None:  # another scanner admitted it a moment ago
            t = conn.execute(text(ORDER_SQL + " WHERE o.id = :k"), {"k": t["id"], "opens": CHECKIN_OPENS_BEFORE_MIN}).mappings().one()
            return _already(t, info)
        record(conn, admin, "check_in", t["id"], override=bool(problems), problems=[p[0] for p in problems])
        n = len(info["seats"])
        return {"result": "admitted", "message": f"Admit {n} {'person' if n == 1 else 'people'}.", "ticket": info}


def _already(t, info) -> dict:
    when = t["checked_in_at"].astimezone(ZoneInfo("Africa/Nairobi")).strftime("%H:%M")
    by = f" by {t['checked_in_by_name']}" if t["checked_in_by_name"] else ""
    return {"result": "already", "message": f"Already admitted at {when}{by}. Don't admit again.", "ticket": info}


# ----------------------------------------------------------------------------- refunds and review


def mark_refund_required(admin: Admin, order_id: uuid.UUID, reason: str) -> None:
    reason = (reason or "").strip()
    if not 3 <= len(reason) <= 200:
        raise AdminError("Say why, in a few words (for example: screening cancelled).")

    def txn(conn):
        o = pay._lock_order(conn, order_id)
        if o["status"] != "paid":
            raise AdminError("Only a paid booking can be marked for refund.")
        pay._set_order(conn, order_id, "refund_required", close_reason=f"admin: {reason}")  # releases the seats
        pay._alert(conn, "refund_required", f"{o['public_ref']}: marked for refund by {admin.name}: {reason}", order_id=order_id)
        pay._email(conn, o, f"Refund for your Sinema City booking {o['public_ref']}",
                   f"We're refunding KES {o['total_kes']:,} for booking {o['public_ref']} ({o['film_title']}). Reason: {reason}.\n\n"
                   "Demo: no real tickets are sold.")
        record(conn, admin, "refund_required", order_id, reason=reason)

    _with_retry(txn)


def mark_refunded(admin: Admin, order_id: uuid.UUID, reference: str) -> None:
    reference = (reference or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9 _./-]{3,64}", reference):
        raise AdminError("Enter the refund reference (3 to 64 letters or numbers), for example the M-Pesa reversal code.")

    def txn(conn):
        o = pay._lock_order(conn, order_id)
        if o["status"] != "refund_required":
            raise AdminError("This booking isn't waiting for a refund.")
        pay._set_order(conn, order_id, "refunded", refund_reference=reference, refunded_by=admin.id)
        conn.execute(text("UPDATE orders SET refunded_at = now() WHERE id = :o"), {"o": order_id})
        conn.execute(text("UPDATE payment_attempts SET needs_refund = false WHERE order_id = :o AND needs_refund"), {"o": order_id})
        conn.execute(
            text("UPDATE admin_alerts SET resolved_at = now(), resolved_by = :b WHERE order_id = :o AND resolved_at IS NULL AND kind = 'refund_required'"),
            {"o": order_id, "b": admin.email},
        )
        pay.log_event(conn, "refunded", order_id=order_id, payload={"reference": reference})
        pay._email(conn, o, f"Refunded: Sinema City booking {o['public_ref']}",
                   f"We've refunded KES {o['total_kes']:,} for booking {o['public_ref']}. Reference: {reference}.\n\nDemo: no real tickets are sold.")
        record(conn, admin, "refunded", order_id, reference=reference)

    _with_retry(txn)


def mark_extra_payment_refunded(admin: Admin, attempt_id: uuid.UUID, reference: str) -> None:
    """A second payment for an order that was already paid: the order stands, the extra money goes back."""
    reference = (reference or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9 _./-]{3,64}", reference):
        raise AdminError("Enter the refund reference (3 to 64 letters or numbers).")
    with engine.begin() as conn:
        a = conn.execute(
            text("UPDATE payment_attempts SET needs_refund = false WHERE id = :a AND needs_refund RETURNING order_id, amount_kes"),
            {"a": attempt_id},
        ).first()
        if a is None:
            raise AdminError("This payment isn't waiting for a refund.")
        conn.execute(
            text("UPDATE admin_alerts SET resolved_at = now(), resolved_by = :b WHERE attempt_id = :a AND resolved_at IS NULL"),
            {"a": attempt_id, "b": admin.email},
        )
        pay.log_event(conn, "extra_payment_refunded", attempt_id=attempt_id, order_id=a.order_id, payload={"reference": reference})
        record(conn, admin, "extra_payment_refunded", a.order_id, attempt_id=str(attempt_id), reference=reference, amount_kes=a.amount_kes)


def resolve_alert(admin: Admin, alert_id: int, note: str) -> None:
    note = (note or "").strip()[:200]
    with engine.begin() as conn:
        row = conn.execute(
            text("UPDATE admin_alerts SET resolved_at = now(), resolved_by = :b WHERE id = :i AND resolved_at IS NULL RETURNING order_id"),
            {"i": alert_id, "b": admin.email},
        ).first()
        if row is None:
            raise AdminError("This alert is already dealt with.")
        record(conn, admin, "alert_resolved", row.order_id, alert_id=alert_id, note=note)


# ----------------------------------------------------------------------------- personal data


def wipe_personal_data() -> int:
    """Name, phone and email go once the screening is more than N days past. Bookings waiting
    for a refund keep theirs until refunded: the refund needs the phone number."""
    with engine.begin() as conn:
        ids = list(
            conn.execute(
                text(
                    """
                    UPDATE orders o
                       SET customer_name = NULL, phone_e164 = NULL, email = NULL, personal_data_wiped_at = now()
                      FROM showtimes st
                     WHERE st.id = o.showtime_id
                       AND st.starts_at < now() - make_interval(days => :d)
                       AND o.personal_data_wiped_at IS NULL
                       AND o.status <> 'refund_required'
                    RETURNING o.id
                    """
                ),
                {"d": settings.personal_data_days},
            ).scalars()
        )
        if ids:
            conn.execute(text("UPDATE payment_attempts SET phone_e164 = NULL WHERE order_id = ANY(:i)"), {"i": ids})
            conn.execute(text("DELETE FROM outbox_emails WHERE order_id = ANY(:i)"), {"i": ids})
        conn.execute(
            text("DELETE FROM dev_mock_mpesa WHERE created_at < now() - make_interval(days => :d)"), {"d": settings.personal_data_days}
        )
    if ids:
        log.info("personal data wiped for %d orders", len(ids))
    return len(ids)
