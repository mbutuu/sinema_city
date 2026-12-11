from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import settings
from app.db import engine
from app.main import app

client = TestClient(app)


def hold(world, *labels):
    r = client.post("/api/orders", json={"showtime_id": world["showtime"], "seat_ids": [world["seat"](s) for s in labels]})
    assert r.status_code == 201, r.text
    return r


def test_hold_sets_order_cookie_and_hides_other_orders(world):
    r = hold(world, "A1", "B2")
    body = r.json()
    assert body["total_kes"] == 1900 and body["status"] == "held"
    oid = body["order_id"]
    assert any(c.startswith("sc_order_") for c in r.cookies)

    with TestClient(app) as stranger:  # no cookie, no token
        assert stranger.get(f"/api/orders/{oid}").status_code == 404
        assert stranger.get(f"/api/orders/{oid}", headers={"X-Order-Token": "guess"}).status_code == 404
    assert client.get(f"/api/orders/{oid}").status_code == 200  # cookie
    assert client.get(f"/api/orders/{oid}", headers={"X-Order-Token": body["access_token"]}).status_code == 200


def test_browser_price_is_ignored(world):
    r = client.post(
        "/api/orders",
        json={"showtime_id": world["showtime"], "seat_ids": [world["seat"]("A1")], "total_kes": 1, "price_kes": 1},
    )
    assert r.json()["total_kes"] == 700


def test_change_and_release_via_api(world):
    body = hold(world, "A1").json()
    h = {"X-Order-Token": body["access_token"]}
    r = client.put(f"/api/orders/{body['order_id']}/seats", json={"seat_ids": [world["seat"]("A2"), world["seat"]("A3")]}, headers=h)
    assert r.status_code == 200 and r.json()["total_kes"] == 1400
    assert client.delete(f"/api/orders/{body['order_id']}", headers=h).status_code == 204
    assert client.delete(f"/api/orders/{body['order_id']}", headers=h).status_code == 409


def test_taken_seats_response(world):
    hold(world, "A1")
    with TestClient(app) as other:
        r = other.post("/api/orders", json={"showtime_id": world["showtime"], "seat_ids": [world["seat"]("A1"), world["seat"]("A2")]})
    assert r.status_code == 409
    assert r.json()["detail"]["seats"] == ["A1"]


def test_validation_errors(world):
    nine = [world["seat"](f"A{n}") for n in range(1, 10)]
    assert client.post("/api/orders", json={"showtime_id": world["showtime"], "seat_ids": nine}).status_code == 422
    assert client.post("/api/orders", json={"showtime_id": world["showtime"], "seat_ids": []}).status_code == 422
    assert client.post("/api/orders", json={"showtime_id": world["showtime"], "seat_ids": ["x"]}).status_code == 422


def test_availability_and_etag(world):
    r1 = client.get(f"/api/showtimes/{world['showtime']}/availability")
    assert r1.json()["taken"] == []
    assert client.get(f"/api/showtimes/{world['showtime']}/availability", headers={"If-None-Match": r1.headers["etag"]}).status_code == 304
    hold(world, "A1")
    r2 = client.get(f"/api/showtimes/{world['showtime']}/availability", headers={"If-None-Match": r1.headers["etag"]})
    assert r2.status_code == 200 and r2.json()["taken"] == [world["seat"]("A1")]


def test_showtime_layout_and_noindex(world):
    r = client.get(f"/api/showtimes/{world['showtime']}")
    body = r.json()
    assert len(body["seats"]) == 20 and body["prices"] == {"standard": 700, "premium": 1200}
    assert body["age_rating"] == "PG" and body["runtime_min"] == 100
    assert r.headers["x-robots-tag"] == "noindex, nofollow"


def test_hold_endpoint_is_rate_limited(world, monkeypatch):
    monkeypatch.setattr(settings, "rate_limits", True)
    codes = [
        client.post("/api/orders", json={"showtime_id": world["showtime"], "seat_ids": [world["seat"]("A1")]}).status_code
        for _ in range(22)
    ]
    assert codes[:1] == [201] and codes[1:20] == [409] * 19 and codes[20:] == [429, 429]
    with engine.connect() as conn:
        assert conn.execute(text("SELECT sum(count) FROM rate_limits")).scalar_one() == 22
