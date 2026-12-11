"""Payment correctness. Every scenario from the brief, against real Postgres and the mock provider."""

import threading
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.booking.claims import claim_seats, taken_seat_ids
from app.config import settings
from app.db import engine
from app.jobs import reconcile
from app.main import app
from app.payments import service
from app.payments.mock import MockProvider, build_callback
from tests.conftest import age_order, run_concurrently

mock = MockProvider()
SECRET = settings.callback_secret

SUCCESS, CANCEL, TIMEOUT, NO_CB_SUCCESS, NO_CB_UNKNOWN, WRONG_AMOUNT, REJECTED, AMBIGUOUS = (
    "254700000001", "254700000002", "254700000003", "254700000005", "254700000006", "254700000007",
    "254700000008", "254700000009",
)


# ----------------------------------------------------------------------------- helpers


def order_with(world, phone=SUCCESS, seats=("A1",), email="buyer@example.com"):
    h = claim_seats(world["showtime"], [world["seat"](s) for s in seats])
    service.update_customer(h.order_id, "Wanjiku", phone, email)
    return h


def pay(order, key=None, provider=mock):
    return service.start_payment(order.order_id, key or uuid.uuid4().hex, provider)


def attempt(order):
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT *, status::text AS status FROM payment_attempts WHERE order_id = :o ORDER BY created_at DESC LIMIT 1"),
            {"o": order.order_id},
        ).mappings().first()


def order_row(order):
    with engine.connect() as conn:
        return conn.execute(text("SELECT *, status::text AS status FROM orders WHERE id = :o"), {"o": order.order_id}).mappings().one()


def deliver(order, times=1):
    cb = mock.resolve(attempt(order)["checkout_request_id"])
    for _ in range(times):
        service.handle_callback(SECRET, cb)
    return cb


def make_due(order, ago_s=0):
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE payment_attempts SET next_query_at = now(), created_at = created_at - make_interval(secs => :s) WHERE order_id = :o"),
            {"o": order.order_id, "s": ago_s},
        )


def confirm(order):
    make_due(order)
    service.reconcile_attempt(attempt(order)["id"], mock)


def events(order):
    with engine.connect() as conn:
        return [r.kind for r in conn.execute(text("SELECT kind FROM payment_events WHERE order_id = :o ORDER BY id"), {"o": order.order_id})]


def alerts(kind=None):
    with engine.connect() as conn:
        return conn.execute(text("SELECT kind, message FROM admin_alerts WHERE (CAST(:k AS text) IS NULL OR kind = :k)"), {"k": kind}).all()


def mock_pushes():
    with engine.connect() as conn:
        return conn.execute(text("SELECT count(*) FROM dev_mock_mpesa")).scalar_one()


# ----------------------------------------------------------------------------- happy path


def test_success_needs_callback_and_query_confirmation(world):
    o = order_with(world, seats=("A1", "B1"))
    pay(o)
    assert order_row(o)["status"] == "payment_pending"
    a = attempt(o)
    assert a["status"] == "pending" and a["amount_kes"] == 1900 and a["checkout_request_id"].startswith("ws_CO_MOCK")

    deliver(o)
    assert order_row(o)["status"] == "payment_pending"  # a callback alone is not trusted
    assert attempt(o)["callback_result_code"] == 0

    confirm(o)
    row, a = order_row(o), attempt(o)
    assert row["status"] == "paid" and row["ticket_token_hash"] is not None
    assert a["status"] == "succeeded" and a["confirmed_via"] == "query" and a["mpesa_receipt"].startswith("MCK")
    assert taken_seat_ids(world["showtime"]) == sorted([world["seat"]("A1"), world["seat"]("B1")])
    assert events(o) == ["push_requested", "push_response", "callback", "status_query", "order_paid"]
    with engine.connect() as conn:
        mail = conn.execute(text("SELECT subject, body FROM outbox_emails")).one()
    assert "/t/" + service.ticket_token(o.order_id) in mail.body


# ----------------------------------------------------------------------------- duplicates and ordering


def test_duplicate_callback_changes_nothing(world):
    o = order_with(world)
    pay(o)
    deliver(o, times=3)
    confirm(o)
    deliver_again = mock.resolve(attempt(o)["checkout_request_id"])
    service.handle_callback(SECRET, deliver_again)
    assert order_row(o)["status"] == "paid"
    assert events(o).count("callback_ignored_duplicate") == 3
    assert events(o).count("order_paid") == 1


def test_concurrent_duplicate_callbacks(world):
    o = order_with(world)
    pay(o)
    cb = mock.resolve(attempt(o)["checkout_request_id"])
    results = run_concurrently(service.handle_callback, [(SECRET, cb)] * 20)
    assert all(r is None for r in results), results
    confirm(o)
    assert order_row(o)["status"] == "paid"
    assert events(o).count("callback") == 20 and events(o).count("callback_ignored_duplicate") == 19


def test_failure_callback_after_success_changes_nothing(world):
    o = order_with(world)
    pay(o)
    cb = deliver(o)
    confirm(o)
    s = cb["Body"]["stkCallback"]
    service.handle_callback(SECRET, build_callback(s["MerchantRequestID"], s["CheckoutRequestID"], 1032))
    assert order_row(o)["status"] == "paid" and attempt(o)["status"] == "succeeded"


class EarlyCallbackProvider(MockProvider):
    """Safaricom's callback lands before our STK-push response has been saved."""

    def stk_push(self, **kw):
        res = super().stk_push(**kw)
        service.handle_callback(SECRET, self.resolve(res.checkout_request_id))
        return res


def test_callback_before_stk_response_is_saved(world):
    o = order_with(world)
    pay(o, provider=EarlyCallbackProvider())
    assert "callback_unmatched" in [e for e in _all_event_kinds()]
    a = attempt(o)
    assert a["callback_result_code"] == 0  # applied when the response was saved, not lost
    confirm(o)
    assert order_row(o)["status"] == "paid"


class RacingCallbackProvider(MockProvider):
    """Callback delivered from another thread at the same moment the response is being saved."""

    def stk_push(self, **kw):
        res = super().stk_push(**kw)
        cb = self.resolve(res.checkout_request_id)
        self.thread = threading.Thread(target=service.handle_callback, args=(SECRET, cb))
        self.thread.start()
        return res


def test_callback_racing_the_stk_response_is_never_lost(world):
    for i in range(30):
        o = order_with(world, seats=(f"A{i % 10 + 1}",)) if i < 10 else order_with(world, seats=(f"B{i % 10 + 1}",)) if i < 20 else None
        if o is None:
            break
        p = RacingCallbackProvider()
        pay(o, provider=p)
        p.thread.join(10)
        assert attempt(o)["callback_result_code"] == 0, f"callback lost on iteration {i}"  # no sweep needed


def _all_event_kinds():
    with engine.connect() as conn:
        return [r.kind for r in conn.execute(text("SELECT kind FROM payment_events ORDER BY id"))]


# ----------------------------------------------------------------------------- not trusting callbacks


def test_wrong_amount_is_never_marked_paid(world):
    o = order_with(world, phone=WRONG_AMOUNT)
    pay(o)
    deliver(o)
    a = attempt(o)
    assert a["status"] == "unknown" and a["review_reason"] == "amount_mismatch" and a["next_query_at"] is None
    make_due(o)
    service.reconcile_attempt(a["id"], mock)  # even though the mock query says success
    assert order_row(o)["status"] == "payment_pending"
    assert alerts("amount_mismatch")
    age_order(o.order_id, hold_ago_s=300, deadline_ago_s=1)
    reconcile.run_once()
    row = order_row(o)
    assert row["status"] == "expired" and row["needs_review"]


def test_wrong_secret_is_404_and_changes_nothing(world):
    o = order_with(world)
    pay(o)
    cb = mock.resolve(attempt(o)["checkout_request_id"])
    c = TestClient(app)
    assert c.post("/api/payments/mpesa/callback/guess", json=cb).status_code == 404
    assert attempt(o)["callback_at"] is None
    r = c.post(f"/api/payments/mpesa/callback/{SECRET}", json=cb)
    assert r.status_code == 200 and r.json() == {"ResultCode": 0, "ResultDesc": "Accepted"}


def test_merchant_request_id_must_match(world):
    o = order_with(world)
    pay(o)
    cb = mock.resolve(attempt(o)["checkout_request_id"])
    cb["Body"]["stkCallback"]["MerchantRequestID"] = "forged"
    service.handle_callback(SECRET, cb)
    a = attempt(o)
    assert a["callback_at"] is None and a["review_reason"] == "merchant_request_id_mismatch"


def test_malformed_and_unknown_callbacks_are_logged_not_applied(world):
    service.handle_callback(SECRET, {"nonsense": True})
    service.handle_callback(SECRET, build_callback("m", "ws_CO_nobody", 0, 700, "RCPT1"))
    assert _all_event_kinds() == ["callback_malformed", "callback_unmatched"]


# ----------------------------------------------------------------------------- no callback / unknown


def test_no_callback_resolved_by_status_query(world):
    o = order_with(world, phone=NO_CB_SUCCESS)
    pay(o)
    service.reconcile_due(mock)
    assert order_row(o)["status"] == "payment_pending"  # not due yet (45 s)
    make_due(o)
    service.reconcile_due(mock)
    assert order_row(o)["status"] == "paid" and attempt(o)["confirmed_via"] == "query"


def test_unknown_status_is_not_a_failure(world):
    o = order_with(world, phone=NO_CB_UNKNOWN)
    pay(o)
    for _ in range(4):
        make_due(o)
        service.reconcile_due(mock)
    a = attempt(o)
    assert a["status"] == "unknown" and a["unknown_count"] == 4
    assert order_row(o)["status"] == "payment_pending"
    # The hold time passes: seats stay with the unresolved payment...
    age_order(o.order_id, hold_ago_s=60, deadline_ago_s=-60)
    reconcile.run_once()
    assert order_row(o)["status"] == "payment_pending"
    with pytest.raises(Exception, match="just taken"):
        claim_seats(world["showtime"], [world["seat"]("A1")])
    # ...until the hard limit: released, flagged for review, attempt still being watched.
    age_order(o.order_id, hold_ago_s=600, deadline_ago_s=1)
    reconcile.run_once()
    row = order_row(o)
    assert row["status"] == "expired" and row["needs_review"] and row["close_reason"] == "payment_unresolved_at_hard_limit"
    assert attempt(o)["status"] == "unknown"


def test_callback_only_fallback_when_query_keeps_saying_unknown(world):
    class QueryAlwaysUnknown(MockProvider):
        def query(self, checkout_request_id):
            return service.QueryResult("unknown", description="The transaction is being processed")

    p = QueryAlwaysUnknown()
    o = order_with(world)
    pay(o, provider=p)
    deliver(o)
    make_due(o)
    service.reconcile_attempt(attempt(o)["id"], p)
    assert order_row(o)["status"] == "payment_pending"  # one unknown: keep waiting
    make_due(o)
    service.reconcile_attempt(attempt(o)["id"], p)
    row, a = order_row(o), attempt(o)
    assert row["status"] == "paid" and row["needs_review"]
    assert a["confirmed_via"] == "callback_only" and a["review_reason"] == "confirmed_by_callback_only"


def test_query_exception_is_unknown_not_failure(world):
    class QueryExplodes(MockProvider):
        def query(self, checkout_request_id):
            raise TimeoutError("sandbox down")

    o = order_with(world)
    pay(o)
    make_due(o)
    service.reconcile_attempt(attempt(o)["id"], QueryExplodes())
    assert attempt(o)["status"] == "unknown" and order_row(o)["status"] == "payment_pending"


# ----------------------------------------------------------------------------- late success


def _expire_with_payment_outstanding(world, o):
    age_order(o.order_id, hold_ago_s=700, deadline_ago_s=1)
    reconcile.run_once()
    assert order_row(o)["status"] == "expired"
    assert taken_seat_ids(world["showtime"]) == []


def test_late_success_seat_still_free_is_reclaimed(world):
    o = order_with(world)
    pay(o)
    _expire_with_payment_outstanding(world, o)
    deliver(o)
    confirm(o)
    row = order_row(o)
    assert row["status"] == "paid" and row["ticket_token_hash"] is not None
    assert taken_seat_ids(world["showtime"]) == [world["seat"]("A1")]
    assert alerts("late_success_reclaimed")


def test_late_success_seat_taken_requires_refund(world):
    o = order_with(world, seats=("A1", "A2"))
    pay(o)
    _expire_with_payment_outstanding(world, o)
    other = claim_seats(world["showtime"], [world["seat"]("A2")])  # someone else takes one seat
    deliver(o)
    confirm(o)
    row, a = order_row(o), attempt(o)
    assert row["status"] == "refund_required" and row["ticket_token_hash"] is None
    assert a["status"] == "succeeded" and a["needs_refund"]
    with engine.connect() as conn:
        owners = dict(conn.execute(text("SELECT seat_id, order_id FROM seat_claims")).all())
        mail = conn.execute(text("SELECT subject FROM outbox_emails WHERE order_id = :o"), {"o": o.order_id}).scalar_one()
    assert owners == {world["seat"]("A2"): other.order_id}  # no partial reclaim, the other buyer keeps A2
    assert "could not keep your seats" in mail
    assert alerts("refund_required")


def test_success_callback_after_failure_is_confirmed_and_handled(world):
    o = order_with(world)
    pay(o)
    cb = mock.resolve(attempt(o)["checkout_request_id"])  # the phone actually paid...
    s = cb["Body"]["stkCallback"]
    service.handle_callback(SECRET, build_callback(s["MerchantRequestID"], s["CheckoutRequestID"], 1037))  # ...but a timeout arrived first
    assert attempt(o)["status"] == "timed_out" and order_row(o)["status"] == "held"
    service.handle_callback(SECRET, cb)
    assert alerts("success_after_failure")
    confirm(o)
    assert order_row(o)["status"] == "paid" and attempt(o)["status"] == "succeeded"


# ----------------------------------------------------------------------------- double-click and retries


def test_double_click_same_key_one_push(world):
    o = order_with(world)
    key = uuid.uuid4().hex
    results = run_concurrently(lambda: pay(o, key), [()] * 20)
    assert all(isinstance(r, service.StartResult) for r in results), results
    assert sum(r.created for r in results) == 1
    assert len({r.attempt_id for r in results}) == 1
    assert mock_pushes() == 1


def test_pay_from_two_tabs_different_keys_one_push(world):
    o = order_with(world)
    results = run_concurrently(lambda: pay(o), [()] * 20)
    assert all(isinstance(r, service.StartResult) for r in results), results
    assert sum(r.created for r in results) == 1 and len({r.attempt_id for r in results}) == 1
    assert mock_pushes() == 1


def test_database_allows_only_one_live_attempt(world):
    o = order_with(world)
    pay(o)
    with pytest.raises(DBAPIError, match="payment_attempts_one_live"):
        with engine.begin() as conn:
            conn.execute(
                text("INSERT INTO payment_attempts (order_id, provider, idempotency_key, amount_kes) VALUES (:o, 'mock', 'another-key', 700)"),
                {"o": o.order_id},
            )


def test_cancel_then_retry_then_limit(world):
    o = order_with(world, phone=CANCEL)
    for i in range(3):
        pay(o)
        deliver(o)
        assert attempt(o)["status"] == "cancelled"
        assert order_row(o)["status"] == ("held" if i < 2 else "failed")
    assert taken_seat_ids(world["showtime"]) == []  # third failure: seats released
    with pytest.raises(service.NotPayable):
        pay(o)


def test_timeout_after_hold_time_releases_seats(world):
    o = order_with(world, phone=TIMEOUT)
    pay(o)
    age_order(o.order_id, hold_ago_s=30, deadline_ago_s=-90)
    deliver(o)
    assert order_row(o)["status"] == "failed"
    assert taken_seat_ids(world["showtime"]) == []


def test_push_rejected_keeps_hold_and_allows_retry(world):
    o = order_with(world, phone=REJECTED)
    pay(o)
    a = attempt(o)
    assert a["status"] == "failed" and "500.001.1001" in a["result_desc"]
    assert order_row(o)["status"] == "held"


def test_ambiguous_push_blocks_retry_until_grace_then_frees_it(world):
    o = order_with(world, phone=AMBIGUOUS)
    first = pay(o)
    a = attempt(o)
    assert a["status"] == "unknown" and a["checkout_request_id"] is None
    assert order_row(o)["status"] == "payment_pending"  # seats kept: a prompt may be on the phone
    assert pay(o).attempt_id == first.attempt_id  # no second prompt yet
    make_due(o, ago_s=service.AMBIGUOUS_GRACE_S + 1)
    service.reconcile_due(mock)
    a = attempt(o)
    assert a["status"] == "failed" and a["needs_review"] and order_row(o)["status"] == "held"


def test_cannot_pay_without_phone_or_after_expiry(world):
    h = claim_seats(world["showtime"], [world["seat"]("A1")])
    with pytest.raises(service.PhoneRequired):
        service.start_payment(h.order_id, uuid.uuid4().hex, mock)
    o = order_with(world, seats=("A2",))
    age_order(o.order_id)
    with pytest.raises(service.NotPayable):
        pay(o)


def test_receipt_cannot_be_counted_twice(world):
    o1, o2 = order_with(world, seats=("A1",)), order_with(world, seats=("A2",))
    pay(o1)
    pay(o2)
    cb1 = deliver(o1)
    a2 = attempt(o2)
    reused = build_callback(a2["merchant_request_id"], a2["checkout_request_id"], 0, 700,
                            cb1["Body"]["stkCallback"]["CallbackMetadata"]["Item"][1]["Value"])
    service.handle_callback(SECRET, reused)
    assert attempt(o2)["review_reason"] == "duplicate_receipt" and attempt(o2)["callback_at"] is None


# ----------------------------------------------------------------------------- audit log and privacy


def test_payment_events_are_append_only(world):
    o = order_with(world)
    pay(o)
    for sql in ("UPDATE payment_events SET kind = 'x'", "DELETE FROM payment_events"):
        with pytest.raises(DBAPIError, match="append-only"):
            with engine.begin() as conn:
                conn.execute(text(sql))


def test_full_phone_numbers_never_reach_the_event_log(world):
    o = order_with(world, phone="0712345601")
    pay(o)
    deliver(o)
    confirm(o)
    with engine.connect() as conn:
        dump = conn.execute(text("SELECT string_agg(payload::text, ' ') FROM payment_events")).scalar_one()
    assert "254712345601" not in dump and "2547*****601" in dump


def test_phone_normalisation():
    assert service.normalize_phone("0712 345 678") == "254712345678"
    assert service.normalize_phone("+254 110 123456") == "254110123456"
    assert service.normalize_phone("712345678") == "254712345678"
    for bad in ("0812345678", "12345", "2547123456789", ""):
        with pytest.raises(service.InvalidPhone):
            service.normalize_phone(bad)


# ----------------------------------------------------------------------------- over HTTP


def test_full_flow_over_http(world):
    c = TestClient(app)
    r = c.post("/api/orders", json={"showtime_id": world["showtime"], "seat_ids": [world["seat"]("B5")]})
    oid = r.json()["order_id"]
    assert c.patch(f"/api/orders/{oid}/customer", json={"name": "Otieno", "phone": "0700000001", "email": "o@example.com"}).status_code == 200
    key = uuid.uuid4().hex
    r1 = c.post(f"/api/orders/{oid}/payments", json={"idempotency_key": key})
    r2 = c.post(f"/api/orders/{oid}/payments", json={"idempotency_key": key})  # double-click
    assert r1.status_code == r2.status_code == 202
    assert r1.json()["attempt_id"] == r2.json()["attempt_id"] and r2.json()["created"] is False
    assert r1.json()["payment"]["code"] == "pending" and "KES 1,200" in r1.json()["payment"]["message"]

    cid = attempt(type("O", (), {"order_id": oid})())["checkout_request_id"]
    assert c.post(f"/api/dev/mock-mpesa/{cid}/deliver", json={}).status_code == 200
    s = c.get(f"/api/orders/{oid}/payment").json()  # inline confirmation: callback is due for a query
    assert s["status"] == "paid" and s["payment"]["code"] == "paid"
    t = c.get("/api/tickets/" + s["ticket_url"].split("/t/")[1]).json()
    assert t["valid"] and t["seats"] == ["B5"] and t["public_ref"].startswith("SC-") and t["qr_payload"].startswith("SC1:")
    assert c.get("/api/tickets/" + "x" * 43).status_code == 404


def test_callback_racing_the_stk_response_forced_worst_interleaving(world, monkeypatch):
    """Force the losing order of events: the callback looks for the attempt (not saved yet),
    then the STK response is saved and committed, and only then is the callback logged as
    unmatched. The per-CheckoutRequestID lock must make this impossible to lose."""
    response_saved = threading.Event()
    real_log_event = service.log_event

    def slow_unmatched(conn, kind, **kw):
        if kind == "callback_unmatched":
            response_saved.wait(timeout=2)  # with the lock, the response saver is blocked on us: time out and go on
        return real_log_event(conn, kind, **kw)

    monkeypatch.setattr(service, "log_event", slow_unmatched)
    o = order_with(world)
    p = RacingCallbackProvider()
    pay(o, provider=p)
    response_saved.set()
    p.thread.join(10)
    assert attempt(o)["callback_result_code"] == 0, "callback lost"
