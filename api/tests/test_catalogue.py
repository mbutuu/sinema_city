from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.booking.claims import claim_seats
from app.db import engine
from app.main import app

c = TestClient(app)


def test_home_lists_bookable_showtimes_with_seats_left_and_price(world):
    with engine.begin() as conn:
        conn.execute(text("UPDATE showtimes SET starts_at = now() + interval '2 hours', ends_at = now() + interval '4 hours', sales_close_at = now() + interval '2 hours 15 minutes'"))
    claim_seats(world["showtime"], [world["seat"]("A1"), world["seat"]("A2")])
    r = c.get("/api/home").json()
    assert r["branch"]["slug"] == "t" and len(r["dates"]) == 7
    assert r["featured"]["slug"] == "f" and r["featured"]["age_rating"] == "PG"
    times = r["now_showing"][0]["times"]
    assert {t["seats_left"] for t in times} == {18, 20} and r["now_showing"][0]["from_kes"] == 700


def test_home_hides_closed_showtimes_and_unknown_branch_falls_back(world):
    with engine.begin() as conn:
        conn.execute(text("UPDATE showtimes SET starts_at = now() - interval '1 hour', ends_at = now() + interval '1 hour', sales_close_at = now() - interval '45 minutes'"))
    r = c.get("/api/home", params={"branch": "nope", "date": "1999-01-01"}).json()
    assert r["branch"]["slug"] == "t" and r["date"] == r["dates"][0] and r["now_showing"] == []


def test_film_page_shows_prices_before_booking(world):
    r = c.get("/api/films/f").json()
    assert r["title"] == "Film" and r["runtime_min"] == 100 and r["age_rating"] == "PG"
    assert {p["seat_type"]: p["lo"] for p in r["prices"]} == {"standard": 700, "premium": 1200}
    assert len(r["days"]) == 7
    assert c.get("/api/films/missing").status_code == 404
