"""The database itself rejects illegal order changes, whatever the application does."""

import itertools

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.booking.claims import claim_seats, reclaim_order_seats
from app.booking.states import STATUSES, TRANSITIONS
from app.db import engine

# A legal path from 'held' to each status.
PATHS = {
    "held": [],
    "payment_pending": ["payment_pending"],
    "paid": ["payment_pending", "paid"],
    "expired": ["expired"],
    "failed": ["payment_pending", "failed"],
    "refund_required": ["payment_pending", "paid", "refund_required"],
    "refunded": ["payment_pending", "paid", "refund_required", "refunded"],
}


def set_status(conn, order_id, s):
    # 'refunded' always needs a refund reference (orders_refunded_has_reference), so the helper gives one.
    ref = "TESTREF123" if s == "refunded" else None
    conn.execute(
        text("UPDATE orders SET status = CAST(:s AS order_status), refund_reference = coalesce(:r, refund_reference) WHERE id = :o"),
        {"s": s, "o": order_id, "r": ref},
    )


def order_in(world, target, seat="A1", channel="web"):
    h = claim_seats(world["showtime"], [world["seat"](seat)], channel=channel)
    with engine.begin() as conn:
        for s in PATHS[target]:
            set_status(conn, h.order_id, s)
    return h.order_id


def test_python_table_matches_database():
    with engine.connect() as conn:
        rows = set(conn.execute(text("SELECT from_status::text, to_status::text FROM order_transitions")).all())
    assert rows == set(TRANSITIONS)


@pytest.mark.parametrize("a, b", [p for p in itertools.product(STATUSES, STATUSES) if p[0] != p[1] and p not in TRANSITIONS])
def test_every_illegal_transition_is_rejected(world, a, b):
    oid = order_in(world, a)
    with pytest.raises(DBAPIError, match="illegal order transition"):
        with engine.begin() as conn:
            set_status(conn, oid, b)


@pytest.mark.parametrize("a, b", sorted(TRANSITIONS - {("held", "paid"), ("expired", "paid"), ("failed", "paid")}))
def test_every_legal_transition_is_accepted(world, a, b):
    oid = order_in(world, a)
    with engine.begin() as conn:
        set_status(conn, oid, b)


def test_held_to_paid_only_at_box_office(world):
    web = order_in(world, "held", "A1")
    with pytest.raises(DBAPIError, match="only allowed for box office"):
        with engine.begin() as conn:
            set_status(conn, web, "paid")
    counter = order_in(world, "held", "A2", channel="box_office")
    with pytest.raises(DBAPIError, match="needs a recorded cash payment"):
        with engine.begin() as conn:
            set_status(conn, counter, "paid")
    with engine.begin() as conn:  # with the cash recorded by a staff member, it's allowed
        staff = conn.execute(
            text("INSERT INTO admin_users (email, name, password_hash) VALUES ('s@example.com', 'S', '$argon2id$x') RETURNING id")
        ).scalar_one()
        conn.execute(
            text("""INSERT INTO payment_attempts (order_id, provider, idempotency_key, amount_kes, status, confirmed_via, staff_id, resolved_at)
                    SELECT id, 'cash', 'cash-sm-test', total_kes, 'succeeded', 'cash', :s, now() FROM orders WHERE id = :o"""),
            {"s": staff, "o": counter},
        )
        set_status(conn, counter, "paid")


def test_orders_must_start_held(world):
    h = claim_seats(world["showtime"], [world["seat"]("A1")])
    with pytest.raises(DBAPIError, match="must start as held"):
        with engine.begin() as conn:
            conn.execute(
                text(
                    """INSERT INTO orders (public_ref, showtime_id, status, total_kes, access_token_hash,
                                           hold_expires_at, payment_deadline_at)
                       VALUES ('SC-X', :s, 'paid', 0, 'x', now(), now())"""
                ),
                {"s": h.showtime_id},
            )


def test_closing_an_order_releases_its_seats(world):
    for target in ("expired", "failed", "refund_required"):
        oid = order_in(world, target)
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM seat_claims WHERE order_id = :o"), {"o": oid}).scalar_one() == 0


def test_paid_order_cannot_lose_a_seat(world):
    oid = order_in(world, "paid")
    with pytest.raises(DBAPIError, match="paid order .* holds 0 of its 1 seats"):
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM seat_claims WHERE order_id = :o"), {"o": oid})


def test_total_must_match_seat_prices(world):
    oid = order_in(world, "held")
    with pytest.raises(DBAPIError, match="does not match seat prices"):
        with engine.begin() as conn:
            conn.execute(text("UPDATE orders SET total_kes = 1 WHERE id = :o"), {"o": oid})


def test_database_caps_seats_at_8(world):
    h = claim_seats(world["showtime"], [world["seat"](f"A{n}") for n in range(1, 9)])
    with pytest.raises(DBAPIError, match="has 9 seats"):
        with engine.begin() as conn:
            conn.execute(
                text("INSERT INTO order_seats VALUES (:o, :s, 'standard', 700)"),
                {"o": h.order_id, "s": world["seat"]("A9")},
            )
            conn.execute(text("UPDATE orders SET total_kes = total_kes + 700 WHERE id = :o"), {"o": h.order_id})


def test_no_claim_for_a_closed_order(world):
    oid = order_in(world, "expired")
    with pytest.raises(DBAPIError, match="cannot claim a seat for an order that is expired"):
        with engine.begin() as conn:
            conn.execute(
                text("INSERT INTO seat_claims (showtime_id, hall_id, seat_id, order_id) VALUES (:s, :h, :seat, :o)"),
                {"s": world["showtime"], "h": world["halls"][0], "seat": world["seat"]("A1"), "o": oid},
            )


def test_claim_must_be_a_seat_the_order_asked_for_in_the_right_hall(world):
    h = claim_seats(world["showtime"], [world["seat"]("A1")])
    for seat, hall in ((world["seat"]("A2"), world["halls"][0]), (world["seat"]("A1", hall=1), world["halls"][1])):
        with pytest.raises(DBAPIError, match="foreign key"):
            with engine.begin() as conn:
                conn.execute(
                    text("INSERT INTO seat_claims (showtime_id, hall_id, seat_id, order_id) VALUES (:s, :h, :seat, :o)"),
                    {"s": world["showtime"], "h": hall, "seat": seat, "o": h.order_id},
                )


def test_late_success_reclaim_when_seats_are_free(world):
    oid = order_in(world, "expired")
    with engine.begin() as conn:
        set_status(conn, oid, "paid")
        assert reclaim_order_seats(conn, oid)


def test_late_success_cannot_issue_a_ticket_for_a_taken_seat(world):
    oid = order_in(world, "expired", "A1")
    claim_seats(world["showtime"], [world["seat"]("A1")])  # someone else took it
    with pytest.raises(DBAPIError, match="paid order .* holds 0 of its 1 seats"):
        with engine.begin() as conn:
            set_status(conn, oid, "paid")
            assert not reclaim_order_seats(conn, oid)  # the caller would roll back here; even if it didn't...
    with engine.begin() as conn:  # ...the commit fails, and refund_required is the only way forward
        set_status(conn, oid, "refund_required")


def test_hall_cannot_have_overlapping_showtimes(world):
    with pytest.raises(DBAPIError, match="conflicting key value violates exclusion constraint"):
        with engine.begin() as conn:
            conn.execute(
                text(
                    """INSERT INTO showtimes (film_id, hall_id, starts_at, ends_at, sales_close_at)
                       SELECT film_id, hall_id, starts_at + interval '30 min', ends_at + interval '30 min', sales_close_at
                         FROM showtimes WHERE id = :s"""
                ),
                {"s": world["showtime"]},
            )
