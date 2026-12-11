"""/api/admin: everything behind the staff login. Staff sell, check in and look up bookings;
managers (role admin) also edit films and showtimes and record refunds."""

import re
import uuid
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.admin import service
from app.admin.auth import COOKIE, Admin, authenticate, create_session, current_admin, end_session, require_admin, same_origin
from app.config import MAX_SEATS_PER_ORDER, settings
from app.db import engine
from app.payments import service as pay
from app.payments.routes import payment_state
from app.ratelimit import client_ip, record_failure, refuse_if_over
from app.security import mask_phone

router = APIRouter(prefix="/api/admin")
NAIROBI = ZoneInfo("Africa/Nairobi")
CLEANING_MIN = 20  # gap after each film before the hall's next show
SEAT_TYPES = ("standard", "premium", "accessible")
TMDB_PATH = re.compile(r"^/[A-Za-z0-9]{10,40}\.(jpg|png)$")


def _err(status: int, code: str, message: str):
    raise HTTPException(status, detail={"code": code, "message": message})


# ----------------------------------------------------------------------------- sign in


class LoginIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=256)


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response):
    same_origin(request)
    # Only failed sign-ins count, so a shift signing in on one connection isn't locked out.
    keys = [(f"admin-login-ip:{client_ip(request)}", 20), (f"admin-login-email:{body.email.strip().lower()}", 5)]
    for key, most in keys:
        refuse_if_over(key, most, 900, "Too many failed sign-ins. Wait 15 minutes, or ask a manager to reset your password.")
    admin = authenticate(body.email, body.password)
    if admin is None:
        for key, _ in keys:
            record_failure(key, 900)
        _err(401, "bad_login", "That email and password don't match an active account.")
    token = create_session(admin)
    response.set_cookie(
        COOKIE, token, max_age=settings.admin_session_hours * 3600, httponly=True, samesite="strict",
        secure=settings.env != "development", path="/",
    )
    return admin.json()


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response):
    same_origin(request)
    end_session(request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path="/")


@router.get("/me")
def me(admin: Admin = Depends(current_admin)):
    return admin.json()


# ----------------------------------------------------------------------------- showtimes


@router.get("/branches")
def branches(_: Admin = Depends(current_admin)):
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """SELECT b.slug, b.name, json_agg(json_build_object('id', h.id, 'name', h.name,
                          'seats', (SELECT count(*) FROM seats s WHERE s.hall_id = h.id)) ORDER BY h.name) AS halls
                     FROM branches b JOIN halls h ON h.branch_id = b.id GROUP BY b.id ORDER BY b.id"""
            )
        ).mappings().all()
    return [dict(r) for r in rows]


def _day(d: str | None) -> date:
    if not d:
        return datetime.now(NAIROBI).date()
    try:
        return date.fromisoformat(d)
    except ValueError:
        _err(422, "bad_date", "Use a date like 2026-12-24.")


@router.get("/showtimes")
def showtimes(branch: str = Query(max_length=40), date: str | None = None, _: Admin = Depends(current_admin)):
    day = _day(date)
    with engine.begin() as conn:
        from app.booking.claims import expire_stale_orders

        expire_stale_orders(conn)
        rows = conn.execute(
            text(
                """
                SELECT st.id, st.starts_at, st.ends_at, st.format, st.sales_close_at > now() AS sales_open,
                       f.id AS film_id, f.title, h.id AS hall_id, h.name AS hall,
                       (SELECT count(*) FROM seats s WHERE s.hall_id = h.id) AS capacity,
                       (SELECT count(*) FROM seat_claims sc JOIN orders o ON o.id = sc.order_id
                         WHERE sc.showtime_id = st.id AND o.status = 'paid') AS sold,
                       (SELECT count(*) FROM seat_claims sc JOIN orders o ON o.id = sc.order_id
                         WHERE sc.showtime_id = st.id AND o.status IN ('held', 'payment_pending')) AS held,
                       (SELECT count(*) FROM order_seats os JOIN orders o ON o.id = os.order_id
                         WHERE o.showtime_id = st.id AND o.checked_in_at IS NOT NULL) AS admitted,
                       EXISTS (SELECT 1 FROM orders o WHERE o.showtime_id = st.id) AS has_orders,
                       (SELECT json_object_agg(seat_type, amount_kes) FROM showtime_prices p WHERE p.showtime_id = st.id) AS prices
                  FROM showtimes st JOIN films f ON f.id = st.film_id JOIN halls h ON h.id = st.hall_id
                  JOIN branches b ON b.id = h.branch_id
                 WHERE b.slug = :b AND (st.starts_at AT TIME ZONE 'Africa/Nairobi')::date = :d
                 ORDER BY st.starts_at, h.name
                """
            ),
            {"b": branch, "d": day},
        ).mappings().all()
    return {"date": day.isoformat(), "showtimes": [dict(r) | {"starts_at": r["starts_at"].isoformat(), "ends_at": r["ends_at"].isoformat()} for r in rows]}


class ShowtimeIn(BaseModel):
    film_id: int = Field(gt=0)
    hall_id: int = Field(gt=0)
    starts_at: str = Field(max_length=40, description="Nairobi local time, e.g. 2026-12-24T18:30")
    format: str = Field(default="2D", pattern="^(2D|3D)$")


@router.post("/showtimes", status_code=201)
def create_showtime(body: ShowtimeIn, admin: Admin = Depends(require_admin)):
    try:
        start = datetime.fromisoformat(body.starts_at)
    except ValueError:
        _err(422, "bad_time", "Use a time like 2026-12-24T18:30.")
    start = start.replace(tzinfo=NAIROBI) if start.tzinfo is None else start
    if start < datetime.now(NAIROBI):
        _err(422, "in_past", "That time has already passed.")
    if start.minute % 5:
        _err(422, "bad_time", "Use a start time on a five-minute mark.")
    with engine.begin() as conn:
        runtime = conn.execute(text("SELECT runtime_min FROM films WHERE id = :f"), {"f": body.film_id}).scalar_one_or_none()
        if runtime is None:
            _err(404, "not_found", "Film not found.")
        try:
            with conn.begin_nested():
                sid = conn.execute(
                    text(
                        """INSERT INTO showtimes (film_id, hall_id, starts_at, ends_at, format, sales_close_at)
                           VALUES (:f, :h, :s, :e, :fmt, :c) RETURNING id"""
                    ),
                    {"f": body.film_id, "h": body.hall_id, "s": start, "e": start + timedelta(minutes=runtime + CLEANING_MIN),
                     "fmt": body.format, "c": start + timedelta(minutes=settings.sales_close_after_start_minutes)},
                ).scalar_one()
        except IntegrityError as e:
            if getattr(e.orig, "sqlstate", None) == "23P01":  # exclusion_violation: the hall is busy
                _err(409, "overlap", "That hall already has a show then (including 20 minutes to clean).")
            _err(422, "bad_showtime", "Check the film and hall.")
        service.record(conn, admin, "showtime_created", showtime_id=sid, starts_at=start.isoformat())
    return {"id": sid}


class PricesIn(BaseModel):
    prices: dict[str, int]


def _check_prices(prices: dict[str, int]) -> None:
    for k, v in prices.items():
        if k not in SEAT_TYPES:
            _err(422, "bad_price", f"Unknown seat type {k}.")
        if not 50 <= v <= 100_000:
            _err(422, "bad_price", "Prices are between KES 50 and KES 100,000.")


@router.patch("/showtimes/{sid}/prices")
def showtime_prices(sid: int, body: PricesIn, admin: Admin = Depends(require_admin)):
    """New holds use the new prices; existing bookings keep the price they were sold at."""
    _check_prices(body.prices)
    with engine.begin() as conn:
        for k, v in body.prices.items():
            conn.execute(
                text("""INSERT INTO showtime_prices (showtime_id, seat_type, amount_kes) VALUES (:s, CAST(:k AS seat_type), :v)
                        ON CONFLICT (showtime_id, seat_type) DO UPDATE SET amount_kes = EXCLUDED.amount_kes"""),
                {"s": sid, "k": k, "v": v},
            )
        service.record(conn, admin, "showtime_prices", showtime_id=sid, prices=body.prices)
    return {"ok": True}


@router.post("/showtimes/{sid}/stop-sales")
def stop_sales(sid: int, admin: Admin = Depends(require_admin)):
    with engine.begin() as conn:
        n = conn.execute(text("UPDATE showtimes SET sales_close_at = now() WHERE id = :s AND sales_close_at > now()"), {"s": sid}).rowcount
        if not n:
            _err(409, "closed", "Sales for this show have already stopped.")
        service.record(conn, admin, "showtime_stop_sales", showtime_id=sid)
    return {"ok": True}


@router.delete("/showtimes/{sid}", status_code=204)
def delete_showtime(sid: int, admin: Admin = Depends(require_admin)):
    with engine.begin() as conn:
        if conn.execute(text("SELECT 1 FROM orders WHERE showtime_id = :s LIMIT 1"), {"s": sid}).first():
            _err(409, "has_orders", "This show has bookings, so it can't be deleted. Stop sales instead, and mark paid bookings for refund.")
        n = conn.execute(text("DELETE FROM showtimes WHERE id = :s"), {"s": sid}).rowcount
        if not n:
            _err(404, "not_found", "Show not found.")
        service.record(conn, admin, "showtime_deleted", showtime_id=sid)


# ----------------------------------------------------------------------------- films


class FilmIn(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    overview: str | None = Field(default=None, max_length=2000)
    runtime_min: int | None = Field(default=None, ge=1, le=600)
    genres: list[str] | None = Field(default=None, max_length=6)
    age_rating: str | None = Field(default=None, pattern="^(GE|PG|16|18)$")
    release_date: date | None = None
    poster_path: str | None = Field(default=None, max_length=60)
    backdrop_path: str | None = Field(default=None, max_length=60)
    prices: dict[str, int] | None = None


def _slug(title: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:100]
    return s or "film"


def _check_film(body: FilmIn) -> None:
    for p in (body.poster_path, body.backdrop_path):
        if p and not TMDB_PATH.match(p):
            _err(422, "bad_image", "Image paths look like /abc123XYZ.jpg (from TMDB).")
    if body.genres and any(not 1 <= len(g) <= 30 for g in body.genres):
        _err(422, "bad_genre", "Genres are 1 to 30 characters each.")
    if body.prices:
        _check_prices(body.prices)


FILM_LIST = """
SELECT f.id, f.slug, f.title, f.overview, f.runtime_min, f.genres, f.age_rating, f.release_date, f.poster_path, f.backdrop_path,
       (SELECT json_object_agg(seat_type, amount_kes) FROM film_prices p WHERE p.film_id = f.id) AS prices,
       (SELECT count(*) FROM showtimes st WHERE st.film_id = f.id AND st.sales_close_at > now()) AS upcoming_shows
  FROM films f
"""


@router.get("/films")
def films(_: Admin = Depends(current_admin)):
    with engine.connect() as conn:
        rows = conn.execute(text(FILM_LIST + " ORDER BY f.release_date DESC NULLS LAST, f.title")).mappings().all()
    return [dict(r) for r in rows]


def _save_prices(conn, film_id: int, prices: dict[str, int]) -> None:
    for k, v in prices.items():
        conn.execute(
            text("""INSERT INTO film_prices (film_id, seat_type, amount_kes) VALUES (:f, CAST(:k AS seat_type), :v)
                    ON CONFLICT (film_id, seat_type) DO UPDATE SET amount_kes = EXCLUDED.amount_kes"""),
            {"f": film_id, "k": k, "v": v},
        )


@router.post("/films", status_code=201)
def create_film(body: FilmIn, admin: Admin = Depends(require_admin)):
    if not body.title or not body.runtime_min or not body.age_rating:
        _err(422, "missing", "A film needs a title, a running time and an age rating.")
    if not body.prices or set(body.prices) != set(SEAT_TYPES):
        _err(422, "missing", "Set a price for each seat type: standard, premium and accessible.")
    _check_film(body)
    with engine.begin() as conn:
        base = _slug(body.title)
        slug, n = base, 2
        while conn.execute(text("SELECT 1 FROM films WHERE slug = :s"), {"s": slug}).first():
            slug, n = f"{base}-{n}", n + 1
        fid = conn.execute(
            text(
                """INSERT INTO films (slug, title, overview, runtime_min, genres, age_rating, release_date, poster_path, backdrop_path)
                   VALUES (:slug, :t, :o, :r, :g, :a, :d, :p, :b) RETURNING id"""
            ),
            {"slug": slug, "t": body.title.strip(), "o": (body.overview or "").strip(), "r": body.runtime_min, "g": body.genres or [],
             "a": body.age_rating, "d": body.release_date, "p": body.poster_path, "b": body.backdrop_path},
        ).scalar_one()
        _save_prices(conn, fid, body.prices)
        service.record(conn, admin, "film_created", film_id=fid, title=body.title)
    return {"id": fid, "slug": slug}


@router.patch("/films/{fid}")
def update_film(fid: int, body: FilmIn, admin: Admin = Depends(require_admin)):
    """Prices here apply to shows created from now on; shows already on sale keep theirs."""
    _check_film(body)
    fields = body.model_dump(exclude_unset=True, exclude={"prices"})
    with engine.begin() as conn:
        if not conn.execute(text("SELECT 1 FROM films WHERE id = :f"), {"f": fid}).first():
            _err(404, "not_found", "Film not found.")
        if "runtime_min" in fields and conn.execute(
            text("SELECT 1 FROM showtimes WHERE film_id = :f AND ends_at > now()"), {"f": fid}
        ).first():
            _err(409, "has_shows", "This film has shows scheduled, so its running time can't change. Delete or finish those shows first.")
        if fields:
            sets = ", ".join(f"{k} = :{k}" for k in fields)
            conn.execute(text(f"UPDATE films SET {sets} WHERE id = :id"), {**fields, "id": fid})
        if body.prices:
            _save_prices(conn, fid, body.prices)
        service.record(conn, admin, "film_updated", film_id=fid, fields=sorted(fields) + (["prices"] if body.prices else []))
    return {"ok": True}


@router.delete("/films/{fid}", status_code=204)
def delete_film(fid: int, admin: Admin = Depends(require_admin)):
    with engine.begin() as conn:
        if conn.execute(text("SELECT 1 FROM showtimes WHERE film_id = :f LIMIT 1"), {"f": fid}).first():
            _err(409, "has_shows", "This film has shows, so it can't be deleted.")
        if not conn.execute(text("DELETE FROM films WHERE id = :f"), {"f": fid}).rowcount:
            _err(404, "not_found", "Film not found.")
        service.record(conn, admin, "film_deleted", film_id=fid)


# ----------------------------------------------------------------------------- bookings

BOOKING_SQL = """
SELECT o.id, o.public_ref, o.status::text AS status, o.channel::text AS channel, o.total_kes, o.customer_name,
       o.phone_e164, o.email, o.checked_in_at, o.created_at, o.needs_review, o.close_reason, o.refund_reference,
       o.personal_data_wiped_at, st.id AS showtime_id, st.starts_at, f.title, b.name AS branch, h.name AS hall,
       (SELECT array_agg(s.row_label || s.number ORDER BY s.row_label, s.number)
          FROM order_seats os JOIN seats s ON s.id = os.seat_id WHERE os.order_id = o.id) AS seats
  FROM orders o JOIN showtimes st ON st.id = o.showtime_id JOIN films f ON f.id = st.film_id
  JOIN halls h ON h.id = st.hall_id JOIN branches b ON b.id = h.branch_id
"""


def _booking_json(r, admin: Admin, full: bool = False) -> dict:
    d = dict(r)
    show_phone = full and admin.role == "admin"  # managers need the number to send a refund
    d["phone"] = d.pop("phone_e164") if show_phone else (mask_phone(d.pop("phone_e164")) if r["phone_e164"] else None)
    d["email"] = d["email"] if show_phone else pay.mask_email(d["email"]) if d["email"] else None
    d["id"] = str(d["id"])
    d["starts_at"] = r["starts_at"].isoformat()
    return d


@router.get("/bookings")
def bookings(
    q: str | None = Query(default=None, max_length=80),
    status: str | None = Query(default=None, pattern="^(held|payment_pending|paid|expired|failed|refund_required|refunded)$"),
    showtime_id: int | None = None,
    admin: Admin = Depends(current_admin),
):
    where, args = ["true"], {}
    if q and q.strip():
        q = q.strip()
        if re.fullmatch(r"(?i)sc-?[0-9a-z]{6}", q):
            where.append("lower(o.public_ref) = lower(:ref)")
            args["ref"] = q.upper() if q[2] == "-" else f"SC-{q[2:].upper()}"
        elif re.fullmatch(r"[0-9 +]{3,16}", q):  # last digits of a phone number
            where.append("o.phone_e164 LIKE :ph")
            args["ph"] = "%" + q.replace(" ", "").replace("+", "")[-9:]
        else:
            where.append("o.customer_name ILIKE :n")
            args["n"] = "%" + q.replace("%", "").replace("_", "") + "%"
    if status:
        where.append("o.status = CAST(:st AS order_status)")
        args["st"] = status
    if showtime_id:
        where.append("o.showtime_id = :sid")
        args["sid"] = showtime_id
    with engine.connect() as conn:
        rows = conn.execute(text(BOOKING_SQL + " WHERE " + " AND ".join(where) + " ORDER BY o.created_at DESC LIMIT 100"), args).mappings().all()
    return [_booking_json(r, admin) for r in rows]


@router.get("/orders/{order_id}")
def order_detail(order_id: uuid.UUID, admin: Admin = Depends(current_admin)):
    with engine.connect() as conn:
        r = conn.execute(text(BOOKING_SQL + " WHERE o.id = :o"), {"o": order_id}).mappings().first()
        if r is None:
            _err(404, "not_found", "Booking not found.")
        attempts = conn.execute(
            text("""SELECT a.id, a.provider::text AS provider, a.status::text AS status, a.amount_kes, a.mpesa_receipt, a.result_code,
                           a.result_desc, a.confirmed_via, a.needs_review, a.review_reason, a.needs_refund, a.created_at, a.resolved_at,
                           u.name AS staff
                      FROM payment_attempts a LEFT JOIN admin_users u ON u.id = a.staff_id
                     WHERE a.order_id = :o ORDER BY a.created_at"""),
            {"o": order_id},
        ).mappings().all()
        events = conn.execute(
            text("SELECT kind, received_at AS at, payload FROM payment_events WHERE order_id = :o ORDER BY id"), {"o": order_id}
        ).mappings().all()
        actions = conn.execute(
            text("""SELECT a.action, a.detail, a.created_at AS at, u.name AS by FROM admin_actions a
                    LEFT JOIN admin_users u ON u.id = a.admin_id WHERE a.order_id = :o ORDER BY a.id"""),
            {"o": order_id},
        ).mappings().all()
        alerts = conn.execute(
            text("SELECT id, kind, message, created_at, resolved_at, resolved_by FROM admin_alerts WHERE order_id = :o ORDER BY id"),
            {"o": order_id},
        ).mappings().all()
    out = _booking_json(r, admin, full=True)
    out["attempts"] = [dict(a) | {"id": str(a["id"])} for a in attempts]
    out["events"] = [dict(e) for e in events]
    out["actions"] = [dict(a) for a in actions]
    out["alerts"] = [dict(a) for a in alerts]
    if r["status"] == "paid":
        out["ticket_url"] = f"/t/{pay.ticket_token(order_id)}"
    return out


class ReasonIn(BaseModel):
    reason: str = Field(max_length=200)


class ReferenceIn(BaseModel):
    reference: str = Field(max_length=64)


@router.post("/orders/{order_id}/refund-required")
def refund_required(order_id: uuid.UUID, body: ReasonIn, admin: Admin = Depends(require_admin)):
    service.mark_refund_required(admin, order_id, body.reason)
    return {"ok": True}


@router.post("/orders/{order_id}/refunded")
def refunded(order_id: uuid.UUID, body: ReferenceIn, admin: Admin = Depends(require_admin)):
    service.mark_refunded(admin, order_id, body.reference)
    return {"ok": True}


@router.post("/attempts/{attempt_id}/refunded")
def attempt_refunded(attempt_id: uuid.UUID, body: ReferenceIn, admin: Admin = Depends(require_admin)):
    service.mark_extra_payment_refunded(admin, attempt_id, body.reference)
    return {"ok": True}


@router.get("/review")
def review(_: Admin = Depends(current_admin)):
    """Everything a person needs to look at: open alerts, refunds owed, money that arrived without an order."""
    with engine.connect() as conn:
        alerts = conn.execute(
            text("""SELECT a.id, a.kind, a.message, a.created_at, a.order_id, o.public_ref
                      FROM admin_alerts a LEFT JOIN orders o ON o.id = a.order_id
                     WHERE a.resolved_at IS NULL ORDER BY a.created_at DESC LIMIT 200""")
        ).mappings().all()
        refunds = conn.execute(
            text(BOOKING_SQL + " WHERE o.status = 'refund_required' ORDER BY o.updated_at")
        ).mappings().all()
        extra = conn.execute(
            text("""SELECT a.id, a.amount_kes, a.mpesa_receipt, a.created_at, o.id AS order_id, o.public_ref
                      FROM payment_attempts a JOIN orders o ON o.id = a.order_id
                     WHERE a.needs_refund AND o.status = 'paid' ORDER BY a.created_at""")
        ).mappings().all()
        unmatched = conn.execute(
            text("""SELECT id, checkout_request_id, received_at, payload FROM payment_events
                     WHERE kind = 'callback_unmatched' AND received_at > now() - interval '7 days'
                       AND NOT EXISTS (SELECT 1 FROM payment_attempts a WHERE a.checkout_request_id = payment_events.checkout_request_id)
                     ORDER BY id DESC LIMIT 50""")
        ).mappings().all()
    admin_stub = Admin(0, "", "", "staff")
    return {
        "alerts": [dict(a) | {"order_id": str(a["order_id"]) if a["order_id"] else None} for a in alerts],
        "refunds": [_booking_json(r, admin_stub) for r in refunds],
        "extra_payments": [dict(e) | {"id": str(e["id"]), "order_id": str(e["order_id"])} for e in extra],
        "unmatched_callbacks": [dict(u) for u in unmatched],
    }


class NoteIn(BaseModel):
    note: str = Field(default="", max_length=200)


@router.post("/alerts/{alert_id}/resolve")
def resolve(alert_id: int, body: NoteIn, admin: Admin = Depends(current_admin)):
    service.resolve_alert(admin, alert_id, body.note)
    return {"ok": True}


# ----------------------------------------------------------------------------- box office


class BoxHoldIn(BaseModel):
    showtime_id: int = Field(gt=0)
    seat_ids: list[int] = Field(min_length=1, max_length=MAX_SEATS_PER_ORDER)
    order_id: uuid.UUID | None = None


@router.post("/box-office/holds", status_code=201)
def box_hold(body: BoxHoldIn, admin: Admin = Depends(current_admin)):
    from app.booking.routes import hold_json

    return hold_json(service.box_office_hold(admin, body.showtime_id, body.seat_ids, body.order_id))


class CashIn(BaseModel):
    received_kes: int = Field(gt=0, le=1_000_000)
    name: str | None = Field(default=None, max_length=80)


@router.post("/box-office/{order_id}/cash")
def box_cash(order_id: uuid.UUID, body: CashIn, admin: Admin = Depends(current_admin)):
    r = service.box_office_cash(admin, order_id, body.received_kes, body.name)
    return {"paid": True, "already_paid": r.already_paid, "change_kes": r.change_kes, "ticket_url": f"/t/{r.ticket_token}"}


class BoxMpesaIn(BaseModel):
    phone: str = Field(max_length=20)
    name: str = Field(default="Box office", max_length=80)
    idempotency_key: str = Field(min_length=8, max_length=64)


def _box_order(order_id: uuid.UUID) -> None:
    with engine.connect() as conn:
        ch = conn.execute(text("SELECT channel::text FROM orders WHERE id = :o"), {"o": order_id}).scalar_one_or_none()
    if ch != "box_office":
        _err(404, "not_found", "Box office sale not found.")


@router.post("/box-office/{order_id}/mpesa", status_code=202)
def box_mpesa(order_id: uuid.UUID, body: BoxMpesaIn, admin: Admin = Depends(current_admin)):
    """The customer pays on their own phone: same STK flow, same checks, as the website."""
    _box_order(order_id)
    pay.update_customer(order_id, body.name or "Box office", body.phone, None)
    pay.start_payment(order_id, body.idempotency_key)
    with engine.begin() as conn:
        service.record(conn, admin, "box_office_mpesa", order_id)
    return payment_state(order_id)


@router.get("/box-office/{order_id}")
def box_status(order_id: uuid.UUID, _: Admin = Depends(current_admin)):
    _box_order(order_id)
    return payment_state(order_id)


@router.delete("/box-office/{order_id}", status_code=204)
def box_release(order_id: uuid.UUID, admin: Admin = Depends(current_admin)):
    _box_order(order_id)
    service.box_office_release(admin, order_id)


# ----------------------------------------------------------------------------- check-in


class CheckinIn(BaseModel):
    code: str = Field(max_length=100)
    branch: str | None = Field(default=None, max_length=40)
    override: bool = False


@router.post("/checkin")
def checkin(body: CheckinIn, admin: Admin = Depends(current_admin)):
    return service.check_in(admin, body.code, body.branch, body.override)
