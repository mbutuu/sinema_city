import hashlib

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import text

from app.booking.claims import taken_seat_ids
from app.db import engine

router = APIRouter(prefix="/api")


@router.get("/branches")
def branches():
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT slug, name, area FROM branches ORDER BY id")).mappings().all()
    return [dict(r) for r in rows]


@router.get("/showtimes/{showtime_id}")
def showtime(showtime_id: int):
    with engine.connect() as conn:
        st = conn.execute(
            text(
                """
                SELECT st.id, st.starts_at, st.ends_at, st.format, st.sales_close_at,
                       st.sales_close_at > now() AS sales_open,
                       f.slug AS film_slug, f.title AS film_title, f.age_rating, f.runtime_min, f.poster_path,
                       h.id AS hall_id, h.name AS hall_name, b.slug AS branch_slug, b.name AS branch_name
                  FROM showtimes st JOIN films f ON f.id = st.film_id
                  JOIN halls h ON h.id = st.hall_id JOIN branches b ON b.id = h.branch_id
                 WHERE st.id = :s
                """
            ),
            {"s": showtime_id},
        ).mappings().first()
        if st is None:
            raise HTTPException(404, detail={"code": "not_found", "message": "Showtime not found."})
        seats = conn.execute(
            text(
                """
                SELECT id, row_label, number, grid_x, grid_y, seat_type::text AS seat_type
                  FROM seats WHERE hall_id = :h AND active ORDER BY grid_y, grid_x
                """
            ),
            {"h": st["hall_id"]},
        ).mappings().all()
        prices = conn.execute(
            text("SELECT seat_type::text AS seat_type, amount_kes FROM showtime_prices WHERE showtime_id = :s ORDER BY amount_kes"),
            {"s": showtime_id},
        ).mappings().all()
    return {
        **{k: v for k, v in st.items() if k != "hall_id"},
        "seats": [dict(s) for s in seats],
        "prices": {p["seat_type"]: p["amount_kes"] for p in prices},
    }


@router.get("/showtimes/{showtime_id}/availability")
def availability(showtime_id: int, request: Request, response: Response):
    taken = taken_seat_ids(showtime_id)
    etag = '"' + hashlib.sha1(",".join(map(str, taken)).encode()).hexdigest()[:16] + '"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = "no-cache"
    return {"showtime_id": showtime_id, "taken": taken}


# ----------------------------------------------------------------------------- home and film pages
from datetime import date as _date, datetime as _dt, timedelta as _td  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

NAIROBI = ZoneInfo("Africa/Nairobi")
DAYS_AHEAD = 7


def _branch(conn, slug: str | None):
    row = None
    if slug:
        row = conn.execute(text("SELECT id, slug, name, area FROM branches WHERE slug = :s"), {"s": slug}).mappings().first()
    if row is None:
        row = conn.execute(text("SELECT id, slug, name, area FROM branches ORDER BY id LIMIT 1")).mappings().first()
    return row


def _dates() -> list[str]:
    today = _dt.now(NAIROBI).date()
    return [(today + _td(days=i)).isoformat() for i in range(DAYS_AHEAD)]


def _pick_date(d: str | None) -> str:
    days = _dates()
    return d if d in days else days[0]


SHOWTIMES_SQL = """
SELECT st.id, st.film_id, st.starts_at, st.format, h.name AS hall,
       (SELECT min(amount_kes) FROM showtime_prices p WHERE p.showtime_id = st.id) AS from_kes,
       (SELECT count(*) FROM seats s WHERE s.hall_id = st.hall_id AND s.active)
         - (SELECT count(*) FROM seat_claims sc JOIN orders o ON o.id = sc.order_id
             WHERE sc.showtime_id = st.id
               AND NOT ((o.status = 'held' AND o.hold_expires_at <= now())
                     OR (o.status = 'payment_pending' AND o.payment_deadline_at <= now()))) AS seats_left
  FROM showtimes st JOIN halls h ON h.id = st.hall_id
 WHERE h.branch_id = :b AND st.sales_close_at > now()
   AND (st.starts_at AT TIME ZONE 'Africa/Nairobi')::date = CAST(:d AS date)
   {extra}
 ORDER BY st.starts_at
"""


def _time_json(r) -> dict:
    return {"id": r.id, "starts_at": r.starts_at.isoformat(), "format": r.format, "hall": r.hall,
            "from_kes": r.from_kes, "seats_left": max(0, r.seats_left)}


FILM_COLS = "f.id, f.slug, f.title, f.overview, f.runtime_min, f.genres, f.poster_path, f.backdrop_path, f.release_date, f.age_rating"


def _film_json(f) -> dict:
    return {k: (v.isoformat() if isinstance(v, _date) else v) for k, v in dict(f).items() if k != "id"}


@router.get("/home")
def home(branch: str | None = None, date: str | None = None):
    """Everything the home page needs in one request."""
    day = _pick_date(date)
    with engine.connect() as conn:
        b = _branch(conn, branch)
        times = conn.execute(text(SHOWTIMES_SQL.format(extra="")), {"b": b["id"], "d": day}).all()
        by_film: dict[int, list] = {}
        for t in times:
            by_film.setdefault(t.film_id, []).append(t)
        films = conn.execute(
            text(f"SELECT {FILM_COLS} FROM films f WHERE f.id = ANY(:ids) ORDER BY f.id"), {"ids": list(by_film)}
        ).mappings().all()
        soon = conn.execute(
            text(f"""SELECT {FILM_COLS} FROM films f
                      WHERE f.release_date > (now() AT TIME ZONE 'Africa/Nairobi')::date
                        AND NOT EXISTS (SELECT 1 FROM showtimes st WHERE st.film_id = f.id)
                      ORDER BY f.release_date, f.id""")
        ).mappings().all()
        branches = conn.execute(text("SELECT slug, name, area FROM branches ORDER BY id")).mappings().all()
    now_showing = [
        _film_json(f) | {"from_kes": min(t.from_kes for t in by_film[f["id"]]),
                         "times": [_time_json(t) for t in by_film[f["id"]]]}
        for f in films
    ]
    return {
        "branch": {k: b[k] for k in ("slug", "name", "area")},
        "branches": [dict(x) for x in branches],
        "date": day,
        "dates": _dates(),
        "featured": now_showing[0] if now_showing else None,  # films are seeded in popularity order
        "now_showing": now_showing,
        "coming_soon": [_film_json(f) for f in soon],
    }


@router.get("/films/{slug}")
def film(slug: str, branch: str | None = None):
    with engine.connect() as conn:
        f = conn.execute(text(f"SELECT {FILM_COLS} FROM films f WHERE f.slug = :s"), {"s": slug}).mappings().first()
        if f is None:
            raise HTTPException(404, detail={"code": "not_found", "message": "Film not found."})
        b = _branch(conn, branch)
        days = []
        for d in _dates():
            rows = conn.execute(text(SHOWTIMES_SQL.format(extra="AND st.film_id = :f")), {"b": b["id"], "d": d, "f": f["id"]}).all()
            days.append({"date": d, "times": [_time_json(t) for t in rows]})
        prices = conn.execute(
            text("""SELECT p.seat_type::text AS seat_type, min(p.amount_kes) AS lo, max(p.amount_kes) AS hi
                      FROM showtime_prices p JOIN showtimes st ON st.id = p.showtime_id
                      JOIN halls h ON h.id = st.hall_id
                     WHERE st.film_id = :f AND h.branch_id = :b AND st.sales_close_at > now()
                     GROUP BY 1 ORDER BY lo"""),
            {"f": f["id"], "b": b["id"]},
        ).mappings().all()
        if not prices:  # not showing here: fall back to the film's own prices
            prices = conn.execute(
                text("SELECT seat_type::text AS seat_type, amount_kes AS lo, amount_kes AS hi FROM film_prices WHERE film_id = :f ORDER BY amount_kes"),
                {"f": f["id"]},
            ).mappings().all()
        branches = conn.execute(text("SELECT slug, name, area FROM branches ORDER BY id")).mappings().all()
    return _film_json(f) | {
        "branch": {k: b[k] for k in ("slug", "name", "area")},
        "branches": [dict(x) for x in branches],
        "prices": [dict(p) for p in prices],
        "days": days,
    }
