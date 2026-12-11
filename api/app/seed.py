"""Development seed: branches and halls from config/brand.json, films from seed/films.json,
invented prices and a week of showtimes from today. Wipes booking data. Never run in production.

    python -m app.seed
"""

import json
import random
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.config import REPO_ROOT, settings
from app.db import engine

LAYOUTS = {
    # rows, seats per row, aisle positions (gap inserted after these seat numbers)
    "small": (8, 12, (6,)),
    "medium": (11, 16, (4, 12)),
    "large": (14, 20, (5, 15)),
}
DAYS = 7
FIRST_SHOW, LAST_START = time(10, 30), time(22, 30)
ADS_AND_TRAILERS, CLEANING = 15, 20  # minutes


def seat_rows(layout: str):
    n_rows, per_row, aisles = LAYOUTS[layout]
    for r in range(n_rows):
        label = chr(ord("A") + r)  # row A is nearest the screen
        x = 0
        for n in range(1, per_row + 1):
            if r >= n_rows - 2:
                kind = "premium"
            elif r == 0 and (n <= 2 or n > per_row - 2):
                kind = "accessible"
            else:
                kind = "standard"
            yield label, n, x, r, kind
            x += 2 if n in aisles else 1


def round_up(dt: datetime, minutes: int = 15) -> datetime:
    extra = (-dt.minute) % minutes
    return (dt + timedelta(minutes=extra)).replace(second=0, microsecond=0)


def main() -> None:
    if settings.env == "production":
        raise SystemExit("refusing to seed a production database")
    brand = json.loads((REPO_ROOT / "config" / "brand.json").read_text())
    films = json.loads((REPO_ROOT / "seed" / "films.json").read_text())["films"]
    overrides = json.loads((REPO_ROOT / "seed" / "film_overrides.json").read_text())
    tz = ZoneInfo(brand["timezone"])
    rng = random.Random(42)

    with engine.begin() as conn:
        conn.execute(
            text("TRUNCATE dev_mock_mpesa, outbox_emails, admin_alerts, payment_events, payment_attempts, seat_claims, order_seats, orders, showtime_prices, showtimes, film_prices, films, seats, halls, branches, rate_limits RESTART IDENTITY CASCADE")
        )
        hall_ids: dict[str, list[int]] = {}
        for b in brand["branches"]:
            bid = conn.execute(
                text("INSERT INTO branches (slug, name, area) VALUES (:slug, :name, :area) RETURNING id"), b
            ).scalar_one()
            hall_ids[b["slug"]] = []
            for h in b["halls"]:
                hid = conn.execute(
                    text("INSERT INTO halls (branch_id, name) VALUES (:b, :n) RETURNING id"), {"b": bid, "n": h["name"]}
                ).scalar_one()
                hall_ids[b["slug"]].append(hid)
                conn.execute(
                    text(
                        "INSERT INTO seats (hall_id, row_label, number, grid_x, grid_y, seat_type) "
                        "VALUES (:h, :r, :n, :x, :y, CAST(:t AS seat_type))"
                    ),
                    [{"h": hid, "r": r, "n": n, "x": x, "y": y, "t": t} for r, n, x, y, t in seat_rows(h["layout"])],
                )

        now_showing = []
        for f in films:
            o = overrides["films"].get(f["slug"])
            if o is None:
                raise SystemExit(f"no age rating / price tier for {f['slug']} in seed/film_overrides.json")
            fid = conn.execute(
                text(
                    """
                    INSERT INTO films (tmdb_id, slug, title, overview, runtime_min, genres, poster_path,
                                       backdrop_path, release_date, age_rating)
                    VALUES (:tmdb_id, :slug, :title, :overview, :runtime_min, :genres, :poster_path,
                            :backdrop_path, :release_date, :age)
                    RETURNING id
                    """
                ),
                {**f, "release_date": date.fromisoformat(f["release_date"]), "age": o["age_rating"]},
            ).scalar_one()
            for seat_type, amount in overrides["tiers"][o["tier"]].items():
                conn.execute(
                    text("INSERT INTO film_prices VALUES (:f, CAST(:t AS seat_type), :a)"),
                    {"f": fid, "t": seat_type, "a": amount},
                )
            if f["status"] == "now_showing":
                now_showing.append((fid, f["runtime_min"]))

        today = datetime.now(tz).date()
        n = 0
        for slug, halls in hall_ids.items():
            lineup = rng.sample(now_showing, k=min(len(now_showing), 3 * len(halls)))
            for day in range(DAYS):
                d = today + timedelta(days=day)
                for i, hid in enumerate(halls):
                    t = datetime.combine(d, FIRST_SHOW, tz) + timedelta(minutes=15 * i)
                    k = 0
                    while t.timetz() <= LAST_START.replace(tzinfo=tz) and t.date() == d:
                        fid, runtime = lineup[(i * 3 + k + day) % len(lineup)]
                        end = t + timedelta(minutes=runtime + ADS_AND_TRAILERS)
                        conn.execute(
                            text(
                                "INSERT INTO showtimes (film_id, hall_id, starts_at, ends_at, sales_close_at) "
                                "VALUES (:f, :h, :s, :e, :c)"
                            ),
                            {"f": fid, "h": hid, "s": t, "e": end,
                             "c": t + timedelta(minutes=settings.sales_close_after_start_minutes)},
                        )
                        n += 1
                        k += 1
                        t = round_up(end + timedelta(minutes=CLEANING))
        seats = conn.execute(text("SELECT count(*) FROM seats")).scalar_one()
    print(f"seeded {len(brand['branches'])} branches, {seats} seats, {len(films)} films, {n} showtimes")


if __name__ == "__main__":
    main()
