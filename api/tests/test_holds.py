import random

import pytest
from sqlalchemy import text

from app.booking import claims
from app.booking.claims import (
    InvalidSeats,
    OrderNotChangeable,
    SalesClosed,
    SeatsTaken,
    claim_seats,
    get_hold,
    release_hold,
    taken_seat_ids,
)
from app.db import engine
from tests.conftest import age_order, run_concurrently


def status(order_id):
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT status::text, needs_review, close_reason FROM orders WHERE id = :o"), {"o": order_id}
        ).one()


def test_hold_prices_and_total_come_from_the_server(world):
    h = claim_seats(world["showtime"], [world["seat"]("A1"), world["seat"]("B1")])
    assert h.total_kes == 700 + 1200
    assert {s["label"]: s["price_kes"] for s in h.seats} == {"A1": 700, "B1": 1200}
    assert h.status == "held"
    assert 470 <= h.seconds_left <= 480  # 8 minutes, from database time
    assert h.access_token and h.public_ref.startswith("SC-")


def test_price_is_fixed_at_hold_time(world):
    h = claim_seats(world["showtime"], [world["seat"]("A1")])
    with engine.begin() as conn:
        conn.execute(text("UPDATE showtime_prices SET amount_kes = 5000 WHERE showtime_id = :s"), {"s": world["showtime"]})
    assert get_hold(h.order_id).total_kes == 700


def test_prices_differ_per_film_and_are_copied_to_showtimes(world):
    with engine.begin() as conn:
        rows = conn.execute(
            text("SELECT seat_type::text, amount_kes FROM showtime_prices WHERE showtime_id = :s ORDER BY 1"),
            {"s": world["showtime"]},
        ).all()
        assert sorted(rows) == [("premium", 1200), ("standard", 700)]
        # Changing the film's price later does not touch showtimes already on sale.
        conn.execute(text("UPDATE film_prices SET amount_kes = 999 WHERE film_id = :f"), {"f": world["film"]})
        assert conn.execute(
            text("SELECT amount_kes FROM showtime_prices WHERE showtime_id = :s AND seat_type = 'standard'"),
            {"s": world["showtime"]},
        ).scalar_one() == 700


@pytest.mark.parametrize(
    "seats, error",
    [
        ([], InvalidSeats),
        (["A1", "A1"], InvalidSeats),
        ([f"A{n}" for n in range(1, 10)], InvalidSeats),  # 9 seats
    ],
)
def test_invalid_requests(world, seats, error):
    with pytest.raises(error):
        claim_seats(world["showtime"], [world["seat"](s) for s in seats])


def test_seat_from_another_hall_is_rejected(world):
    with pytest.raises(InvalidSeats):
        claim_seats(world["showtime"], [world["seat"]("A1", hall=1)])


def test_sales_closed(world):
    with engine.begin() as conn:
        conn.execute(text("UPDATE showtimes SET sales_close_at = now() - interval '1 second' WHERE id = :s"), {"s": world["showtime"]})
    with pytest.raises(SalesClosed):
        claim_seats(world["showtime"], [world["seat"]("A1")])


def test_same_seat_different_showtimes_are_independent(world):
    claim_seats(world["showtime"], [world["seat"]("A1")])
    claim_seats(world["other_showtime"], [world["seat"]("A1", hall=1)])


def test_taken_error_names_only_the_lost_seats(world):
    claim_seats(world["showtime"], [world["seat"]("A2"), world["seat"]("A4")])
    with pytest.raises(SeatsTaken) as e:
        claim_seats(world["showtime"], [world["seat"](s) for s in ("A1", "A2", "A3", "A4")])
    assert e.value.extra["seats"] == ["A2", "A4"]
    assert "A2, A4 were just taken" in e.value.message
    # nothing from the failed request was kept
    assert taken_seat_ids(world["showtime"]) == sorted([world["seat"]("A2"), world["seat"]("A4")])


def test_expired_hold_is_cleared_inside_the_claiming_transaction(world):
    a1 = world["seat"]("A1")
    old = claim_seats(world["showtime"], [a1])
    age_order(old.order_id)
    assert taken_seat_ids(world["showtime"]) == []  # shown as free immediately
    new = claim_seats(world["showtime"], [a1])
    assert status(old.order_id) == ("expired", False, "hold_expired")
    assert taken_seat_ids(world["showtime"]) == [a1]
    assert new.order_id != old.order_id


def test_unresolved_payment_keeps_seats_after_hold_time_until_hard_limit(world):
    a1 = world["seat"]("A1")
    h = claim_seats(world["showtime"], [a1])
    with engine.begin() as conn:
        conn.execute(text("UPDATE orders SET status = 'payment_pending' WHERE id = :o"), {"o": h.order_id})
    age_order(h.order_id, hold_ago_s=60, deadline_ago_s=-60)  # hold over, hard limit not yet
    with pytest.raises(SeatsTaken):
        claim_seats(world["showtime"], [a1])
    assert status(h.order_id)[0] == "payment_pending"

    age_order(h.order_id, hold_ago_s=180, deadline_ago_s=1)  # hard limit passed
    claim_seats(world["showtime"], [a1])
    assert status(h.order_id) == ("expired", True, "payment_unresolved_at_hard_limit")


def test_change_seats_is_atomic_and_keeps_expiry(world):
    st = world["showtime"]
    h = claim_seats(st, [world["seat"]("A1"), world["seat"]("A2")])
    claim_seats(st, [world["seat"]("A5")])  # someone else
    with pytest.raises(SeatsTaken):
        claim_seats(st, [world["seat"]("A1"), world["seat"]("A5")], order_id=h.order_id)
    assert sorted(get_hold(h.order_id).seat_ids) == sorted([world["seat"]("A1"), world["seat"]("A2")])

    changed = claim_seats(st, [world["seat"]("A2"), world["seat"]("B3")], order_id=h.order_id)
    assert changed.total_kes == 700 + 1200
    assert changed.hold_expires_at == h.hold_expires_at
    assert world["seat"]("A1") not in taken_seat_ids(st)


def test_cannot_change_an_expired_hold(world):
    h = claim_seats(world["showtime"], [world["seat"]("A1")])
    age_order(h.order_id)
    with pytest.raises(OrderNotChangeable):
        claim_seats(world["showtime"], [world["seat"]("A2")], order_id=h.order_id)


def test_release(world):
    h = claim_seats(world["showtime"], [world["seat"]("A1")])
    assert release_hold(h.order_id)
    assert taken_seat_ids(world["showtime"]) == []
    assert status(h.order_id)[0] == "expired"
    assert not release_hold(h.order_id)  # second release changes nothing


def test_concurrent_claims_while_many_holds_expire(world):
    """Expiry cleanup runs inside every claim transaction; many claimers clearing the same
    stale holds at once must not deadlock or double-sell."""
    st = world["showtime"]
    row = [world["seat"](f"A{n}") for n in range(1, 11)] + [world["seat"](f"B{n}") for n in range(1, 11)]
    for rnd in range(20):
        for i in range(0, 20, 2):
            age_order(claim_seats(st, row[i : i + 2]).order_id)
        rng = random.Random(rnd)
        reqs = [(st, rng.sample(row, 3)) for _ in range(30)]
        results = run_concurrently(claim_seats, reqs)
        assert all(isinstance(r, (claims.Hold, SeatsTaken)) for r in results), results
        assert sum(isinstance(r, claims.Hold) for r in results) >= 1
        with engine.begin() as conn:
            conn.execute(text("TRUNCATE seat_claims, order_seats, orders CASCADE"))
