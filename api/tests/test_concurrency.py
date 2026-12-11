"""The non-negotiables: a seat is never sold twice, and multi-seat holds are all-or-nothing."""

import random

import httpx
from sqlalchemy import text

from app.booking import claims
from app.booking.claims import Busy, SeatsTaken, claim_seats
from app.db import engine
from tests.conftest import run_concurrently


def claim_rows(showtime_id):
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT seat_id, order_id FROM seat_claims WHERE showtime_id = :s"), {"s": showtime_id}
        ).all()


def test_50_concurrent_claims_for_one_seat_exactly_one_wins(world):
    seat = world["seat"]("A3")
    results = run_concurrently(claim_seats, [(world["showtime"], [seat])] * 50)

    wins = [r for r in results if isinstance(r, claims.Hold)]
    taken = [r for r in results if isinstance(r, SeatsTaken)]
    other = [r for r in results if not isinstance(r, (claims.Hold, SeatsTaken))]
    assert len(wins) == 1, other
    assert len(taken) == 49
    assert other == []
    assert all(e.extra["seats"] == ["A3"] for e in taken)
    rows = claim_rows(world["showtime"])
    assert rows == [(seat, wins[0].order_id)]
    with engine.connect() as conn:  # losers left nothing behind
        assert conn.execute(text("SELECT count(*) FROM orders")).scalar_one() == 1


def test_50_concurrent_http_requests_for_one_seat(world, live_api):
    seat = world["seat"]("A5")

    def post():
        with httpx.Client(base_url=live_api, timeout=30) as c:
            return c.post("/api/orders", json={"showtime_id": world["showtime"], "seat_ids": [seat]})

    responses = run_concurrently(post, [()] * 50)
    assert not [r for r in responses if isinstance(r, Exception)]
    codes = sorted(r.status_code for r in responses)
    assert codes == [201] + [409] * 49, codes
    for r in responses:
        if r.status_code == 409:
            body = r.json()["detail"]
            assert body["code"] == "seats_taken" and body["seats"] == ["A5"]
    assert len(claim_rows(world["showtime"])) == 1


def test_overlapping_multi_seat_requests_never_partial(world):
    """200 rounds of 8 concurrent requests for overlapping runs of seats in a 10-seat row,
    in random seat order (to provoke lock-order deadlocks)."""
    st = world["showtime"]
    row = [world["seat"](f"A{n}") for n in range(1, 11)]
    retries_before = claims.STATS["retries"]
    busy = 0

    for round_no in range(200):
        rng = random.Random(round_no)
        requests = []
        for _ in range(8):
            start = rng.randrange(0, 8)
            seats = row[start : start + rng.randint(2, 3)]
            rng.shuffle(seats)
            requests.append((st, seats))
        results = run_concurrently(claim_seats, requests)

        unexpected = [r for r in results if not isinstance(r, (claims.Hold, SeatsTaken, Busy))]
        assert unexpected == [], f"round {round_no}: {unexpected!r}"
        busy += sum(isinstance(r, Busy) for r in results)

        rows = claim_rows(st)
        owner = {}
        for seat_id, order_id in rows:
            assert seat_id not in owner, "seat claimed twice"
            owner[seat_id] = order_id
        for (_, wanted), r in zip(requests, results):
            if isinstance(r, claims.Hold):
                # winner owns every seat it asked for: no partial bookings
                assert all(owner.get(s) == r.order_id for s in wanted)
                assert sorted(r.seat_ids) == sorted(wanted)
            elif isinstance(r, SeatsTaken):
                # each seat reported as lost really is held by someone else
                assert r.extra["seat_ids"] and all(s in owner for s in r.extra["seat_ids"])
        with engine.connect() as conn:
            # every order that exists owns all its seats (failed attempts rolled back entirely)
            bad = conn.execute(
                text(
                    """SELECT o.id FROM orders o
                        WHERE (SELECT count(*) FROM order_seats WHERE order_id = o.id)
                           <> (SELECT count(*) FROM seat_claims WHERE order_id = o.id)"""
                )
            ).all()
            assert bad == []
            conn.execute(text("TRUNCATE seat_claims, order_seats, orders CASCADE"))
            conn.commit()

    retries = claims.STATS["retries"] - retries_before
    print(f"\n[overlap] 1600 requests: {retries} deadlock retries, {busy} gave up as busy")
    assert busy == 0


def test_same_seats_opposite_order_no_deadlock(world):
    st = world["showtime"]
    a, b = world["seat"]("A1"), world["seat"]("A2")
    for _ in range(50):
        results = run_concurrently(claim_seats, [(st, [a, b]), (st, [b, a])] * 5)
        assert sum(isinstance(r, claims.Hold) for r in results) == 1
        assert all(isinstance(r, (claims.Hold, SeatsTaken)) for r in results), results
        with engine.begin() as conn:
            conn.execute(text("TRUNCATE seat_claims, order_seats, orders CASCADE"))


def test_concurrent_seat_change_and_new_hold(world):
    """Changing seats races a stranger for the same seat: exactly one gets it, and the
    order that loses the race keeps the seats it already had."""
    st = world["showtime"]
    a1, a2 = world["seat"]("A1"), world["seat"]("A2")
    for _ in range(30):
        mine = claim_seats(st, [a1])
        results = run_concurrently(
            lambda kind: claim_seats(st, [a1, a2], order_id=mine.order_id) if kind == "change" else claim_seats(st, [a2]),
            [("change",), ("new",)],
        )
        assert sum(isinstance(r, claims.Hold) for r in results) == 1
        owner = dict(claim_rows(st))
        assert owner[a1] == mine.order_id  # never lost my original seat
        assert a2 in owner
        with engine.begin() as conn:
            conn.execute(text("TRUNCATE seat_claims, order_seats, orders CASCADE"))
