"""Admin: sign-in, roles, box office, check-in (once only), refunds, the personal-data wipe."""

import secrets
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.admin import service as admin_service
from app.admin.auth import hash_password
from app.booking.claims import claim_seats, taken_seat_ids
from app.config import settings
from app.db import engine
from app.main import app
from app.payments import service
from app.payments.mock import MockProvider
from tests.conftest import run_concurrently

ORIGIN = {"Origin": settings.web_base_url}
mock = MockProvider()


# ----------------------------------------------------------------------------- helpers


def make_user(role="admin", email=None, name=None):
    email = email or f"{role}-{secrets.token_hex(3)}@example.com"
    pw = secrets.token_urlsafe(16)
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO admin_users (email, name, role, password_hash) VALUES (:e, :n, CAST(:r AS admin_role), :h)"),
            {"e": email, "n": name or role.title(), "r": role, "h": hash_password(pw)},
        )
    return email, pw


def signed_in(role="admin", name=None) -> TestClient:
    email, pw = make_user(role, name=name)
    c = TestClient(app, headers=ORIGIN)
    r = c.post("/api/admin/login", json={"email": email, "password": pw})
    assert r.status_code == 200, r.text
    return c


def show_now(world, key="showtime", minutes_from_now=30):
    """Move a showtime so its doors are open now."""
    with engine.begin() as conn:
        conn.execute(
            text("""UPDATE showtimes SET starts_at = now() + make_interval(mins => :m),
                                         ends_at = now() + make_interval(mins => :m + 120),
                                         sales_close_at = now() + make_interval(mins => :m + 15) WHERE id = :s"""),
            {"m": minutes_from_now, "s": world[key]},
        )


def cash_sale(c, world, *labels, key="showtime"):
    h = c.post("/api/admin/box-office/holds", json={"showtime_id": world[key], "seat_ids": [world["seat"](s, 0 if key == "showtime" else 1) for s in labels]})
    assert h.status_code == 201, h.text
    oid = h.json()["order_id"]
    r = c.post(f"/api/admin/box-office/{oid}/cash", json={"received_kes": h.json()["total_kes"]})
    assert r.status_code == 200, r.text
    return oid, r.json()["ticket_url"].split("/t/")[1]


def row(oid):
    with engine.connect() as conn:
        return conn.execute(text("SELECT *, status::text AS status FROM orders WHERE id = :o"), {"o": oid}).mappings().one()


# ----------------------------------------------------------------------------- sign in and access


def test_passwords_are_argon2id_and_login_works():
    email, pw = make_user("staff")
    with engine.connect() as conn:
        h = conn.execute(text("SELECT password_hash FROM admin_users WHERE email = :e"), {"e": email}).scalar_one()
    assert h.startswith("$argon2id$") and pw not in h
    c = TestClient(app, headers=ORIGIN)
    assert c.post("/api/admin/login", json={"email": email, "password": "wrong-password-123"}).status_code == 401
    unknown = c.post("/api/admin/login", json={"email": "nobody@example.com", "password": "whatever-123456"})
    assert unknown.status_code == 401 and unknown.json()["detail"]["code"] == "bad_login"  # same answer: no account probing
    r = c.post("/api/admin/login", json={"email": email.upper(), "password": pw})
    assert r.status_code == 200 and r.json()["role"] == "staff"
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert c.get("/api/admin/me").json()["email"] == email


def test_short_passwords_are_refused():
    with pytest.raises(ValueError):
        hash_password("short")


def test_admin_api_needs_a_session():
    c = TestClient(app, headers=ORIGIN)
    for method, path in [("get", "/api/admin/me"), ("get", "/api/admin/bookings"), ("post", "/api/admin/checkin")]:
        r = getattr(c, method)(path, **({"json": {"code": "x"}} if method == "post" else {}))
        assert r.status_code == 401, path
    c.cookies.set("sc_admin", "made-up-token")
    assert c.get("/api/admin/me").status_code == 401


def test_changes_must_come_from_our_own_site():
    c = signed_in("admin")
    no_origin = TestClient(app, cookies=c.cookies)
    evil = TestClient(app, cookies=c.cookies, headers={"Origin": "https://evil.example"})
    for client in (no_origin, evil):
        assert client.post("/api/admin/checkin", json={"code": "SC-ABCDEF"}).json()["detail"]["code"] == "bad_origin"
        assert client.get("/api/admin/me").status_code == 200  # reading is fine
    email, pw = make_user("staff")
    assert evil.post("/api/admin/login", json={"email": email, "password": pw}).status_code == 403


def test_allowed_origins_outside_development(monkeypatch):
    monkeypatch.setattr(settings, "env", "production")
    assert settings.admin_origins() == {settings.web_base_url}  # the e2e test build isn't trusted in production
    monkeypatch.setattr(settings, "admin_extra_origins", "https://box.example.com/ , ")
    assert settings.admin_origins() == {settings.web_base_url, "https://box.example.com"}


def test_staff_cannot_do_manager_things(world):
    staff = signed_in("staff")
    assert staff.get("/api/admin/bookings").status_code == 200
    assert staff.post("/api/admin/films", json={"title": "X"}).status_code == 403
    assert staff.post(f"/api/admin/showtimes/{world['showtime']}/stop-sales").status_code == 403
    assert staff.post(f"/api/admin/orders/{uuid.uuid4()}/refunded", json={"reference": "ABC123"}).status_code == 403


def test_logout_ends_the_session_on_the_server():
    c = signed_in("staff")
    token = c.cookies.get("sc_admin")
    assert c.post("/api/admin/logout").status_code == 204
    replay = TestClient(app, headers=ORIGIN)
    replay.cookies.set("sc_admin", token)
    assert replay.get("/api/admin/me").status_code == 401


def test_sessions_expire():
    c = signed_in("staff")
    with engine.begin() as conn:
        conn.execute(text("UPDATE admin_sessions SET expires_at = now() - interval '1 second'"))
    assert c.get("/api/admin/me").status_code == 401


def test_deactivated_users_are_signed_out():
    c = signed_in("staff")
    with engine.begin() as conn:
        conn.execute(text("UPDATE admin_users SET active = false"))
    assert c.get("/api/admin/me").status_code == 401


def test_login_is_rate_limited(monkeypatch):
    monkeypatch.setattr(settings, "rate_limits", True)
    with engine.connect() as conn:  # fixed 15-minute windows: don't start a test right before one rolls over
        left = 900 - conn.execute(text("SELECT extract(epoch FROM now())::numeric % 900")).scalar_one()
    if left < 10:
        import time

        time.sleep(float(left) + 0.5)
    email, pw = make_user("staff")
    c = TestClient(app, headers=ORIGIN)
    codes = [c.post("/api/admin/login", json={"email": email, "password": "wrong-password-123"}).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]
    # even the right password waits out the window: guessing can't continue in parallel with it
    assert c.post("/api/admin/login", json={"email": email, "password": pw}).status_code == 429


def test_successful_logins_are_not_rate_limited(monkeypatch):
    """A whole shift signs in from one connection: only failures count towards the limit."""
    monkeypatch.setattr(settings, "rate_limits", True)
    email, pw = make_user("staff")
    c = TestClient(app, headers=ORIGIN)
    assert [c.post("/api/admin/login", json={"email": email, "password": pw}).status_code for _ in range(25)] == [200] * 25


# ----------------------------------------------------------------------------- box office


def test_box_office_cash_sale(world):
    c = signed_in("staff", name="Kevin")
    h = c.post("/api/admin/box-office/holds", json={"showtime_id": world["showtime"], "seat_ids": [world["seat"]("A1"), world["seat"]("B1")]})
    assert h.status_code == 201
    oid, total = h.json()["order_id"], h.json()["total_kes"]
    assert total == 1900
    short = c.post(f"/api/admin/box-office/{oid}/cash", json={"received_kes": 1000})
    assert short.status_code == 409 and "less than the total" in short.json()["detail"]["message"]
    r = c.post(f"/api/admin/box-office/{oid}/cash", json={"received_kes": 2000, "name": "Achieng"})
    assert r.status_code == 200 and r.json()["change_kes"] == 100
    again = c.post(f"/api/admin/box-office/{oid}/cash", json={"received_kes": 2000})
    assert again.json()["already_paid"] is True  # a double tap doesn't record the cash twice

    o = row(oid)
    assert o["status"] == "paid" and o["channel"] == "box_office" and o["sold_by"] is not None
    with engine.connect() as conn:
        atts = conn.execute(text("SELECT provider::text, staff_id, amount_kes FROM payment_attempts WHERE order_id = :o"), {"o": oid}).all()
    assert len(atts) == 1 and atts[0].provider == "cash" and atts[0].staff_id and atts[0].amount_kes == 1900
    ticket = TestClient(app).get(r.json()["ticket_url"].replace("/t/", "/api/tickets/")).json()
    assert ticket["valid"] and ticket["customer_name"] == "Achieng"
    # the website can't have those seats now
    web = TestClient(app).post("/api/orders", json={"showtime_id": world["showtime"], "seat_ids": [world["seat"]("A1")]})
    assert web.status_code == 409


def test_box_office_and_website_race_for_one_seat(world, live_api):
    """Ten box office terminals and ten phones want A5 at the same moment: exactly one gets it."""
    email, pw = make_user("staff")
    with httpx.Client(base_url=live_api, headers=ORIGIN) as staff:
        assert staff.post("/api/admin/login", json={"email": email, "password": pw}).status_code == 200
        cookie = staff.cookies.get("sc_admin")
    seat = world["seat"]("A5")

    def box():
        with httpx.Client(base_url=live_api, headers=ORIGIN, cookies={"sc_admin": cookie}) as s:
            return s.post("/api/admin/box-office/holds", json={"showtime_id": world["showtime"], "seat_ids": [seat]}).status_code

    def phone():
        return httpx.post(f"{live_api}/api/orders", json={"showtime_id": world["showtime"], "seat_ids": [seat]}).status_code

    codes = run_concurrently(lambda f: f(), [(box,)] * 10 + [(phone,)] * 10)
    assert sorted(codes).count(201) == 1 and codes.count(409) == 19, codes


def test_box_office_mpesa_sale(world):
    c = signed_in("staff")
    oid = c.post("/api/admin/box-office/holds", json={"showtime_id": world["showtime"], "seat_ids": [world["seat"]("A2")]}).json()["order_id"]
    r = c.post(f"/api/admin/box-office/{oid}/mpesa", json={"phone": "0700 000 001", "name": "Walk-in", "idempotency_key": uuid.uuid4().hex})
    assert r.status_code == 202 and r.json()["payment"]["code"] == "pending"
    with engine.connect() as conn:
        cid = conn.execute(text("SELECT checkout_request_id FROM payment_attempts WHERE order_id = :o"), {"o": oid}).scalar_one()
    service.handle_callback(settings.callback_secret, mock.resolve(cid))
    with engine.begin() as conn:
        conn.execute(text("UPDATE payment_attempts SET next_query_at = now() WHERE order_id = :o"), {"o": oid})
    s = c.get(f"/api/admin/box-office/{oid}").json()  # the status call runs the due query inline
    assert s["payment"]["code"] == "paid" and s["ticket_url"].startswith("/t/")


def test_box_office_routes_only_touch_box_office_orders(world):
    c = signed_in("staff")
    web = claim_seats(world["showtime"], [world["seat"]("A3")])
    assert c.post(f"/api/admin/box-office/{web.order_id}/cash", json={"received_kes": 700}).status_code == 404
    assert c.post("/api/admin/box-office/holds", json={"showtime_id": world["showtime"], "seat_ids": [world["seat"]("A4")], "order_id": str(web.order_id)}).status_code == 404


def test_database_refuses_paid_without_cash(world):
    staff_id = None
    box = claim_seats(world["showtime"], [world["seat"]("A6")], channel="box_office")
    web = claim_seats(world["showtime"], [world["seat"]("A7")])
    with pytest.raises(DBAPIError, match="needs a recorded cash payment"):
        with engine.begin() as conn:
            conn.execute(text("UPDATE orders SET status = 'paid' WHERE id = :o"), {"o": box.order_id})
    with pytest.raises(DBAPIError, match="payment_attempts_cash_rules"):
        with engine.begin() as conn:  # cash must name the staff member
            conn.execute(
                text("""INSERT INTO payment_attempts (order_id, provider, idempotency_key, amount_kes, status, confirmed_via, resolved_at)
                        VALUES (:o, 'cash', 'cash-test-1', 700, 'succeeded', 'cash', now())"""),
                {"o": box.order_id},
            )
    make_user("staff")
    with engine.connect() as conn:
        staff_id = conn.execute(text("SELECT id FROM admin_users")).scalar_one()
    with pytest.raises(DBAPIError, match="only allowed for box office"):
        with engine.begin() as conn:  # a cash row doesn't make a web order payable without M-Pesa
            conn.execute(
                text("""INSERT INTO payment_attempts (order_id, provider, idempotency_key, amount_kes, status, confirmed_via, staff_id, resolved_at)
                        VALUES (:o, 'cash', 'cash-test-2', 700, 'succeeded', 'cash', :s, now())"""),
                {"o": web.order_id, "s": staff_id},
            )
            conn.execute(text("UPDATE orders SET status = 'paid' WHERE id = :o"), {"o": web.order_id})


# ----------------------------------------------------------------------------- check-in


def test_check_in_admits_once(world):
    show_now(world)
    c = signed_in("staff", name="Kevin")
    oid, token = cash_sale(c, world, "A1", "A2")
    first = c.post("/api/admin/checkin", json={"code": f"SC1:{token}", "branch": "t"}).json()
    assert first["result"] == "admitted" and first["message"] == "Admit 2 people." and first["ticket"]["seats"] == ["A1", "A2"]
    second = c.post("/api/admin/checkin", json={"code": f"SC1:{token}", "branch": "t"}).json()
    assert second["result"] == "already" and "by Kevin" in second["message"] and "Don't admit again" in second["message"]
    by_ref = c.post("/api/admin/checkin", json={"code": row(oid)["public_ref"].lower()}).json()
    assert by_ref["result"] == "already"


def test_two_scanners_racing_admit_once(world, live_api):
    show_now(world)
    c = signed_in("staff")
    _, token = cash_sale(c, world, "A1")
    email, pw = make_user("staff")
    with httpx.Client(base_url=live_api, headers=ORIGIN) as s:
        s.post("/api/admin/login", json={"email": email, "password": pw})
        cookie = s.cookies.get("sc_admin")

    def scan():
        with httpx.Client(base_url=live_api, headers=ORIGIN, cookies={"sc_admin": cookie}) as s:
            return s.post("/api/admin/checkin", json={"code": f"SC1:{token}"}).json()["result"]

    results = run_concurrently(scan, [()] * 20)
    assert results.count("admitted") == 1 and results.count("already") == 19, results


def test_database_refuses_a_second_check_in(world):
    show_now(world)
    c = signed_in("staff")
    oid, token = cash_sale(c, world, "A1")
    c.post("/api/admin/checkin", json={"code": f"SC1:{token}"})
    with pytest.raises(DBAPIError, match="already checked in"):
        with engine.begin() as conn:
            conn.execute(text("UPDATE orders SET checked_in_at = now() WHERE id = :o"), {"o": oid})
    unpaid = claim_seats(world["showtime"], [world["seat"]("A9")])
    with pytest.raises(DBAPIError, match="only a paid order"):
        with engine.begin() as conn:
            conn.execute(text("UPDATE orders SET checked_in_at = now(), checked_in_by = (SELECT min(id) FROM admin_users) WHERE id = :o"), {"o": unpaid.order_id})


def test_check_in_rejections_and_override(world):
    c = signed_in("staff")
    # tomorrow's show: wrong time
    oid, token = cash_sale(c, world, "A1")
    r = c.post("/api/admin/checkin", json={"code": f"SC1:{token}"}).json()
    assert r["result"] == "wrong_time" and r["can_override"]
    assert row(oid)["checked_in_at"] is None
    # right time, wrong cinema
    show_now(world)
    r = c.post("/api/admin/checkin", json={"code": f"SC1:{token}", "branch": "somewhere-else"}).json()
    assert r["result"] == "wrong_branch"
    r = c.post("/api/admin/checkin", json={"code": f"SC1:{token}", "branch": "somewhere-else", "override": True}).json()
    assert r["result"] == "admitted"
    with engine.connect() as conn:
        d = conn.execute(text("SELECT detail FROM admin_actions WHERE action = 'check_in' AND order_id = :o"), {"o": oid}).scalar_one()
    assert d["override"] is True and d["problems"] == ["wrong_branch"]  # overrides are on record
    # not a ticket at all, or a made-up one
    assert c.post("/api/admin/checkin", json={"code": "hello"}).json()["result"] == "not_found"
    assert c.post("/api/admin/checkin", json={"code": "SC1:" + "x" * 43}).json()["result"] == "not_found"


def test_refunded_ticket_is_not_admitted(world):
    show_now(world)
    mgr = signed_in("admin")
    oid, token = cash_sale(mgr, world, "A1")
    assert mgr.post(f"/api/admin/orders/{oid}/refund-required", json={"reason": "screening cancelled"}).status_code == 200
    r = mgr.post("/api/admin/checkin", json={"code": f"SC1:{token}"}).json()
    assert r["result"] == "not_valid" and "being refunded" in r["message"]


# ----------------------------------------------------------------------------- refunds


def test_refund_flow(world):
    mgr = signed_in("admin")
    oid, _ = cash_sale(mgr, world, "A1", "A2")
    with engine.begin() as conn:
        conn.execute(text("UPDATE orders SET email = 'buyer@example.com' WHERE id = :o"), {"o": oid})
    assert mgr.post(f"/api/admin/orders/{oid}/refund-required", json={"reason": "no"}).status_code == 409  # say why
    assert mgr.post(f"/api/admin/orders/{oid}/refund-required", json={"reason": "projector broke"}).status_code == 200
    assert row(oid)["status"] == "refund_required"
    assert world["seat"]("A1") not in taken_seat_ids(world["showtime"])  # seats go back on sale
    review = mgr.get("/api/admin/review").json()
    assert [r["public_ref"] for r in review["refunds"]] == [row(oid)["public_ref"]]
    assert mgr.post(f"/api/admin/orders/{oid}/refunded", json={"reference": "<script>"}).status_code == 409
    assert mgr.post(f"/api/admin/orders/{oid}/refunded", json={"reference": "QK12AB34CD"}).status_code == 200
    o = row(oid)
    assert o["status"] == "refunded" and o["refund_reference"] == "QK12AB34CD" and o["refunded_by"]
    assert mgr.get("/api/admin/review").json()["refunds"] == []
    with engine.connect() as conn:
        subjects = [r.subject for r in conn.execute(text("SELECT subject FROM outbox_emails WHERE order_id = :o ORDER BY id"), {"o": oid})]
    assert subjects[-2].startswith("Refund for") and subjects[-1].startswith("Refunded")
    detail = mgr.get(f"/api/admin/orders/{oid}").json()
    assert [a["action"] for a in detail["actions"]][-2:] == ["refund_required", "refunded"]


def test_database_requires_a_refund_reference(world):
    mgr = signed_in("admin")
    oid, _ = cash_sale(mgr, world, "A1")
    mgr.post(f"/api/admin/orders/{oid}/refund-required", json={"reason": "projector broke"})
    with pytest.raises(DBAPIError, match="orders_refunded_has_reference"):
        with engine.begin() as conn:
            conn.execute(text("UPDATE orders SET status = 'refunded' WHERE id = :o"), {"o": oid})


def test_admin_actions_cannot_be_edited(world):
    mgr = signed_in("admin")
    cash_sale(mgr, world, "A1")
    for sql in ("UPDATE admin_actions SET action = 'nothing'", "DELETE FROM admin_actions"):
        with pytest.raises(DBAPIError, match="append-only"):
            with engine.begin() as conn:
                conn.execute(text(sql))


# ----------------------------------------------------------------------------- bookings and privacy


def test_staff_see_masked_contacts_and_managers_see_them_in_detail(world):
    h = claim_seats(world["showtime"], [world["seat"]("A1")])
    service.update_customer(h.order_id, "Wanjiku Njeri", "0712345678", "wanjiku@example.com")
    staff = signed_in("staff")
    found = staff.get("/api/admin/bookings", params={"q": "345678"}).json()
    assert len(found) == 1 and found[0]["phone"] != "254712345678" and "345678" not in found[0]["phone"]
    assert found[0]["email"] != "wanjiku@example.com"
    assert staff.get(f"/api/admin/orders/{h.order_id}").json()["phone"] != "254712345678"
    mgr = signed_in("admin")
    assert mgr.get(f"/api/admin/orders/{h.order_id}").json()["phone"] == "254712345678"
    assert len(mgr.get("/api/admin/bookings", params={"q": "wanjiku"}).json()) == 1
    assert len(mgr.get("/api/admin/bookings", params={"q": h.public_ref.lower()}).json()) == 1


def test_personal_data_is_wiped_30_days_after_the_screening(world):
    old = claim_seats(world["showtime"], [world["seat"]("A1")])
    keep_for_refund = claim_seats(world["showtime"], [world["seat"]("A2")])
    recent = claim_seats(world["other_showtime"], [world["seat"]("A1", 1)])
    for o in (old, keep_for_refund, recent):
        service.update_customer(o.order_id, "Wanjiku", "0712345678", "w@example.com")
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO outbox_emails (order_id, to_email, subject, body) VALUES (:o, 'w@example.com', 's', 'b')"), {"o": old.order_id})
        conn.execute(text("UPDATE orders SET status = 'expired' WHERE id = :o"), {"o": old.order_id})
        # keep_for_refund: paid by M-Pesa then owed a refund (simulated with the allowed transitions)
        conn.execute(text("UPDATE orders SET status = 'payment_pending' WHERE id = :o"), {"o": keep_for_refund.order_id})
        conn.execute(text("UPDATE orders SET status = 'expired' WHERE id = :o"), {"o": keep_for_refund.order_id})
        conn.execute(text("UPDATE orders SET status = 'refund_required' WHERE id = :o"), {"o": keep_for_refund.order_id})
        conn.execute(
            text("""UPDATE showtimes SET starts_at = now() - interval '31 days', ends_at = now() - interval '31 days' + interval '2 hours',
                                         sales_close_at = now() - interval '31 days' WHERE id = :s"""),
            {"s": world["showtime"]},
        )
    assert admin_service.wipe_personal_data() == 1
    o = row(old.order_id)
    assert (o["customer_name"], o["phone_e164"], o["email"]) == (None, None, None) and o["personal_data_wiped_at"]
    assert row(keep_for_refund.order_id)["phone_e164"] == "254712345678"  # needed to send the refund
    assert row(recent.order_id)["phone_e164"] == "254712345678"
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM outbox_emails WHERE order_id = :o"), {"o": old.order_id}).scalar_one() == 0
    assert admin_service.wipe_personal_data() == 0
    with pytest.raises(DBAPIError, match="orders_wiped_is_empty"):
        with engine.begin() as conn:
            conn.execute(text("UPDATE orders SET phone_e164 = '254712345678' WHERE id = :o"), {"o": old.order_id})


# ----------------------------------------------------------------------------- films and showtimes


def test_films_and_showtimes(world):
    mgr = signed_in("admin")
    bad = mgr.post("/api/admin/films", json={"title": "New", "runtime_min": 90, "age_rating": "PG", "prices": {"standard": 500}})
    assert bad.status_code == 422
    f = mgr.post("/api/admin/films", json={
        "title": "Nairobi Nights", "runtime_min": 95, "age_rating": "16", "genres": ["Drama"],
        "poster_path": "/abcdefghij123.jpg", "prices": {"standard": 650, "premium": 1100, "accessible": 650},
    })
    assert f.status_code == 201 and f.json()["slug"] == "nairobi-nights"
    fid = f.json()["id"]
    assert mgr.patch(f"/api/admin/films/{fid}", json={"poster_path": "https://evil/x.jpg"}).status_code == 422
    hall = world["halls"][0]
    s = mgr.post("/api/admin/showtimes", json={"film_id": fid, "hall_id": hall, "starts_at": "2031-01-05T18:30"})
    assert s.status_code == 201
    sid = s.json()["id"]
    clash = mgr.post("/api/admin/showtimes", json={"film_id": fid, "hall_id": hall, "starts_at": "2031-01-05T19:30"})
    assert clash.status_code == 409 and clash.json()["detail"]["code"] == "overlap"
    assert mgr.post("/api/admin/showtimes", json={"film_id": fid, "hall_id": hall, "starts_at": "2020-01-01T10:00"}).status_code == 422
    with engine.connect() as conn:
        prices = dict(conn.execute(text("SELECT seat_type::text, amount_kes FROM showtime_prices WHERE showtime_id = :s"), {"s": sid}).all())
    assert prices == {"standard": 650, "premium": 1100, "accessible": 650}

    # a held order keeps its price when the show's price changes
    h = claim_seats(sid, [world["seat"]("A1")])
    assert mgr.patch(f"/api/admin/showtimes/{sid}/prices", json={"prices": {"standard": 900}}).status_code == 200
    assert row(h.order_id)["total_kes"] == 650
    assert claim_seats(sid, [world["seat"]("A2")]).total_kes == 900
    # running time is locked while shows are scheduled; deleting needs no bookings
    assert mgr.patch(f"/api/admin/films/{fid}", json={"runtime_min": 200}).status_code == 409
    assert mgr.delete(f"/api/admin/showtimes/{sid}").status_code == 409
    assert mgr.delete(f"/api/admin/films/{fid}").status_code == 409
    assert mgr.post(f"/api/admin/showtimes/{sid}/stop-sales").status_code == 200
    closed = TestClient(app).post("/api/orders", json={"showtime_id": sid, "seat_ids": [world["seat"]("A5")]})
    assert closed.status_code == 409 and closed.json()["detail"]["code"] == "sales_closed"
    listing = mgr.get("/api/admin/showtimes", params={"branch": "t", "date": "2031-01-05"}).json()["showtimes"]
    assert listing[0]["held"] == 2 and listing[0]["sales_open"] is False
