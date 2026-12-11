"""claim_seats: the ONLY way a seat gets taken (web hold, seat change, box office, late-success reclaim).

Correctness does not depend on anything in this file being race-free: the database's
UNIQUE (showtime_id, seat_id) on seat_claims decides who gets a seat. This code makes the
outcome all-or-nothing (one transaction), keeps lock order stable (sorted seat ids) to
avoid deadlocks, retries the rare deadlock/serialization failure, and reports exactly
which seats were lost.
"""

from __future__ import annotations

import logging
import random
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.config import MAX_SEATS_PER_ORDER, settings
from app.db import engine
from app.security import hash_token, new_public_ref, new_token

log = logging.getLogger(__name__)

RETRYABLE_SQLSTATES = {"40P01", "40001"}  # deadlock_detected, serialization_failure
MAX_ATTEMPTS = 4
STATS = {"retries": 0}  # observed deadlock/serialization retries (tests report this)


class BookingError(Exception):
    status = 400
    code = "invalid_request"

    def __init__(self, message: str, **extra):
        super().__init__(message)
        self.message = message
        self.extra = extra


class InvalidSeats(BookingError):
    code = "invalid_seats"


class SalesClosed(BookingError):
    status = 409
    code = "sales_closed"


class OrderNotChangeable(BookingError):
    status = 409
    code = "order_not_changeable"


class SeatsTaken(BookingError):
    status = 409
    code = "seats_taken"

    def __init__(self, seat_ids: list[int], labels: list[str]):
        word = "Seat" if len(labels) == 1 else "Seats"
        verb = "was" if len(labels) == 1 else "were"
        super().__init__(
            f"{word} {', '.join(labels)} {verb} just taken by someone else. Pick another seat.",
            seat_ids=seat_ids,
            seats=labels,
        )


class Busy(BookingError):
    status = 503
    code = "busy"


@dataclass
class Hold:
    order_id: uuid.UUID
    public_ref: str
    showtime_id: int
    status: str
    total_kes: int
    seat_ids: list[int]
    hold_expires_at: datetime
    seconds_left: int
    access_token: str | None = None  # only returned when the order is created
    seats: list[dict] = field(default_factory=list)


# ----------------------------------------------------------------------------- helpers


def _sqlstate(exc: DBAPIError) -> str | None:
    return getattr(exc.orig, "sqlstate", None)


def _with_retry(fn):
    """Run fn(conn) in its own transaction, retrying deadlocks and serialization failures."""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            with engine.begin() as conn:
                return fn(conn)
        except DBAPIError as exc:
            if _sqlstate(exc) in RETRYABLE_SQLSTATES and attempt < MAX_ATTEMPTS:
                STATS["retries"] += 1
                log.warning("claim retry %s after %s", attempt, _sqlstate(exc))
                time.sleep(random.uniform(0.005, 0.03) * attempt)
                continue
            if _sqlstate(exc) in RETRYABLE_SQLSTATES:
                raise Busy("Lots of people are booking right now. Please try again.") from exc
            raise
    raise AssertionError("unreachable")


def expire_stale_orders(conn: Connection, showtime_id: int | None = None) -> int:
    """Expire holds past their time, and unresolved payments past the hard limit.

    Runs inside the caller's transaction. SKIP LOCKED: an order someone else is working on
    (for example a payment callback) is left to them. The order trigger deletes the claims.
    """
    rows = conn.execute(
        text(
            """
            UPDATE orders o
               SET status = 'expired',
                   needs_review = (o.status = 'payment_pending'),
                   close_reason = CASE WHEN o.status = 'held' THEN 'hold_expired'
                                       ELSE 'payment_unresolved_at_hard_limit' END
              FROM (SELECT id FROM orders
                     WHERE (CAST(:sid AS int) IS NULL OR showtime_id = :sid)
                       AND ((status = 'held' AND hold_expires_at <= now())
                         OR (status = 'payment_pending' AND payment_deadline_at <= now()))
                     ORDER BY id
                     FOR UPDATE SKIP LOCKED) stale
             WHERE o.id = stale.id
            RETURNING o.id
            """
        ),
        {"sid": showtime_id},
    ).all()
    return len(rows)


def _validate(conn: Connection, showtime_id: int, seat_ids: list[int]) -> tuple[int, dict[int, dict]]:
    if not seat_ids:
        raise InvalidSeats("Pick at least one seat.")
    if len(seat_ids) != len(set(seat_ids)):
        raise InvalidSeats("The same seat was picked twice.")
    if len(seat_ids) > MAX_SEATS_PER_ORDER:
        raise InvalidSeats(f"You can book up to {MAX_SEATS_PER_ORDER} seats at a time.")

    st = conn.execute(
        text("SELECT hall_id, sales_close_at > now() AS open FROM showtimes WHERE id = :s"),
        {"s": showtime_id},
    ).first()
    if st is None:
        raise InvalidSeats("That showtime does not exist.")
    if not st.open:
        raise SalesClosed("Booking for this showtime has closed.")

    rows = conn.execute(
        text(
            """
            SELECT s.id, s.row_label, s.number, s.seat_type::text AS seat_type, s.active,
                   p.amount_kes
              FROM seats s
              LEFT JOIN showtime_prices p ON p.showtime_id = :s AND p.seat_type = s.seat_type
             WHERE s.id = ANY(:ids) AND s.hall_id = :hall
            """
        ),
        {"s": showtime_id, "ids": seat_ids, "hall": st.hall_id},
    ).all()
    seats = {r.id: r._asdict() for r in rows}
    if len(seats) != len(seat_ids) or not all(s["active"] for s in seats.values()):
        raise InvalidSeats("One or more of those seats does not exist in this hall.")
    if any(s["amount_kes"] is None for s in seats.values()):
        raise InvalidSeats("This seat type has no price for this showtime.")
    return st.hall_id, seats


def _insert_claims(conn: Connection, showtime_id: int, hall_id: int, order_id, seat_ids: list[int]) -> set[int]:
    """Insert claims in sorted order. Returns the seat ids actually claimed."""
    got = conn.execute(
        text(
            """
            INSERT INTO seat_claims (showtime_id, hall_id, seat_id, order_id)
            SELECT :s, :hall, sid, :oid FROM unnest(CAST(:ids AS int[])) AS sid ORDER BY sid
            ON CONFLICT ON CONSTRAINT seat_claims_one_per_seat DO NOTHING
            RETURNING seat_id
            """
        ),
        {"s": showtime_id, "hall": hall_id, "oid": order_id, "ids": sorted(seat_ids)},
    ).scalars()
    return set(got)


def _labels(seats: dict[int, dict], ids) -> list[str]:
    return [f"{seats[i]['row_label']}{seats[i]['number']}" for i in sorted(ids, key=lambda i: (seats[i]["row_label"], seats[i]["number"]))]


def _load_hold(conn: Connection, order_id, access_token: str | None = None) -> Hold:
    o = conn.execute(
        text(
            """
            SELECT id, public_ref, showtime_id, status::text AS status, total_kes, hold_expires_at,
                   GREATEST(0, ceil(extract(epoch FROM hold_expires_at - now())))::int AS seconds_left
              FROM orders WHERE id = :o
            """
        ),
        {"o": order_id},
    ).one()
    seats = conn.execute(
        text(
            """
            SELECT os.seat_id, s.row_label, s.number, os.seat_type::text AS seat_type, os.price_kes
              FROM order_seats os JOIN seats s ON s.id = os.seat_id
             WHERE os.order_id = :o ORDER BY s.row_label, s.number
            """
        ),
        {"o": order_id},
    ).all()
    return Hold(
        order_id=o.id,
        public_ref=o.public_ref,
        showtime_id=o.showtime_id,
        status=o.status,
        total_kes=o.total_kes,
        seat_ids=[s.seat_id for s in seats],
        hold_expires_at=o.hold_expires_at,
        seconds_left=o.seconds_left,
        access_token=access_token,
        seats=[
            {"seat_id": s.seat_id, "label": f"{s.row_label}{s.number}", "seat_type": s.seat_type, "price_kes": s.price_kes}
            for s in seats
        ],
    )


# ----------------------------------------------------------------------------- public API


def claim_seats(
    showtime_id: int,
    seat_ids: list[int],
    *,
    order_id: uuid.UUID | None = None,
    channel: str = "web",
) -> Hold:
    """Claim seats for a new order, or change the seats of an existing held order.

    All requested seats are claimed or none are. Raises SeatsTaken naming the lost seats.
    Changing seats keeps the original hold expiry (a hold can't be extended by fiddling).
    """
    seat_ids = [int(s) for s in seat_ids]
    if channel not in ("web", "box_office"):
        raise InvalidSeats("Unknown sales channel.")

    def txn(conn: Connection) -> Hold:
        hall_id, seats = _validate(conn, showtime_id, seat_ids)
        expire_stale_orders(conn, showtime_id)

        token = None
        if order_id is None:
            token = new_token()
            oid = None
            for _ in range(5):  # public_ref collisions are rare; retry inside a savepoint
                try:
                    with conn.begin_nested():
                        oid = conn.execute(
                            text(
                                """
                                INSERT INTO orders (public_ref, showtime_id, channel, total_kes,
                                                    access_token_hash, hold_expires_at, payment_deadline_at)
                                VALUES (:ref, :s, CAST(:ch AS order_channel), 0, :tok,
                                        now() + make_interval(mins => :hold),
                                        now() + make_interval(mins => :hard))
                                RETURNING id
                                """
                            ),
                            {
                                "ref": new_public_ref(),
                                "s": showtime_id,
                                "ch": channel,
                                "tok": hash_token(token),
                                "hold": settings.hold_minutes,
                                "hard": settings.payment_hard_limit_minutes,
                            },
                        ).scalar_one()
                    break
                except IntegrityError as exc:
                    if "public_ref" not in str(exc.orig):
                        raise
            if oid is None:
                raise Busy("Could not create a booking reference. Please try again.")
            to_add, to_remove = sorted(seat_ids), []
        else:
            oid = order_id
            o = conn.execute(
                text(
                    """
                    SELECT showtime_id, status::text AS status, hold_expires_at > now() AS live
                      FROM orders WHERE id = :o FOR UPDATE
                    """
                ),
                {"o": oid},
            ).first()
            if o is None or o.showtime_id != showtime_id:
                raise OrderNotChangeable("That booking was not found for this showtime.")
            if o.status != "held" or not o.live:
                raise OrderNotChangeable("This booking can no longer be changed. Start a new one.")
            current = set(
                conn.execute(text("SELECT seat_id FROM order_seats WHERE order_id = :o"), {"o": oid}).scalars()
            )
            to_add = sorted(set(seat_ids) - current)
            to_remove = sorted(current - set(seat_ids))

        if to_remove:  # cascades to the claims
            conn.execute(
                text("DELETE FROM order_seats WHERE order_id = :o AND seat_id = ANY(:ids)"),
                {"o": oid, "ids": to_remove},
            )
        if to_add:
            conn.execute(
                text(
                    """
                    INSERT INTO order_seats (order_id, seat_id, seat_type, price_kes)
                    SELECT :o, sid, s.seat_type, p.amount_kes
                      FROM unnest(CAST(:ids AS int[])) AS sid
                      JOIN seats s ON s.id = sid
                      JOIN showtime_prices p ON p.showtime_id = :s AND p.seat_type = s.seat_type
                    """
                ),
                {"o": oid, "ids": to_add, "s": showtime_id},
            )
            got = _insert_claims(conn, showtime_id, hall_id, oid, to_add)
            lost = set(to_add) - got
            if lost:
                raise SeatsTaken(sorted(lost), _labels(seats, lost))  # rolls back everything

        # Total is always computed by the database from the fixed seat prices.
        conn.execute(
            text(
                "UPDATE orders SET total_kes = (SELECT sum(price_kes) FROM order_seats WHERE order_id = :o) WHERE id = :o"
            ),
            {"o": oid},
        )
        return _load_hold(conn, oid, token)

    return _with_retry(txn)


def reclaim_order_seats(conn: Connection, order_id) -> bool:
    """Late success: try to take back ALL of an order's original seats, inside the caller's
    transaction (which has already moved the order to a live status). True if every seat
    was reclaimed. On False the caller must roll back. Same claim insert as claim_seats."""
    o = conn.execute(
        text("SELECT o.showtime_id, s.hall_id FROM orders o JOIN showtimes s ON s.id = o.showtime_id WHERE o.id = :o"),
        {"o": order_id},
    ).one()
    expire_stale_orders(conn, o.showtime_id)
    wanted = list(conn.execute(text("SELECT seat_id FROM order_seats WHERE order_id = :o"), {"o": order_id}).scalars())
    got = _insert_claims(conn, o.showtime_id, o.hall_id, order_id, wanted)
    return got == set(wanted)


def release_hold(order_id: uuid.UUID) -> bool:
    """Customer gave up the hold. Only a plain held order can be released this way."""

    def txn(conn: Connection) -> bool:
        res = conn.execute(
            text(
                """
                UPDATE orders SET status = 'expired', close_reason = 'released_by_customer'
                 WHERE id = :o AND status = 'held'
                RETURNING id
                """
            ),
            {"o": order_id},
        ).first()
        return res is not None

    return _with_retry(txn)


def get_hold(order_id: uuid.UUID) -> Hold:
    with engine.begin() as conn:
        # Expire lazily so the status the customer sees is never stale.
        sid = conn.execute(text("SELECT showtime_id FROM orders WHERE id = :o"), {"o": order_id}).scalar_one()
        expire_stale_orders(conn, sid)
        return _load_hold(conn, order_id)


def taken_seat_ids(showtime_id: int, conn: Connection | None = None) -> list[int]:
    """Seats taken right now. Claims of holds that have run out count as free: the next
    claim_seats call clears them in its own transaction."""
    sql = text(
        """
        SELECT sc.seat_id
          FROM seat_claims sc JOIN orders o ON o.id = sc.order_id
         WHERE sc.showtime_id = :s
           AND NOT ((o.status = 'held' AND o.hold_expires_at <= now())
                 OR (o.status = 'payment_pending' AND o.payment_deadline_at <= now()))
         ORDER BY sc.seat_id
        """
    )
    if conn is not None:
        return list(conn.execute(sql, {"s": showtime_id}).scalars())
    with engine.connect() as c:
        return list(c.execute(sql, {"s": showtime_id}).scalars())
