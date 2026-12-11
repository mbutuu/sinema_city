"""Daraja adapter against a fake HTTP server shaped like the official docs' samples.
(Live sandbox behaviour is checked separately with scripts/daraja_sandbox_check.py.)"""

import base64
import json

import httpx
import pytest

from app.config import settings
from app.payments import daraja

DOC_SAMPLE_PASSWORD = "MTc0Mzc5YmZiMjc5ZjlhYTliZGJjZjE1OGU5N2RkNzFhNDY3Y2QyZTBjODkzMDU5YjEwZjc4ZTZiNzJhZGExZWQyYzkxOTIwMjEwNjI4MDkyNDA4"
DOC_SAMPLE_TS = "20210628092408"


def test_password_matches_the_docs_sample():
    decoded = base64.b64decode(DOC_SAMPLE_PASSWORD).decode()
    passkey = decoded[len("174379"):-len(DOC_SAMPLE_TS)]  # the public sandbox test passkey in the sample
    assert daraja.password("174379", passkey, DOC_SAMPLE_TS) == DOC_SAMPLE_PASSWORD


def provider(handler, monkeypatch):
    monkeypatch.setattr(settings, "daraja_consumer_key", "k")
    monkeypatch.setattr(settings, "daraja_consumer_secret", "s")
    monkeypatch.setattr(settings, "daraja_passkey", "pk")
    daraja.DarajaProvider._token = None
    seen = []

    def wrapped(request: httpx.Request):
        seen.append(request)
        if request.url.path == "/oauth/v1/generate":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": "3599"})
        return handler(request)

    return daraja.DarajaProvider(httpx.Client(transport=httpx.MockTransport(wrapped))), seen


def push(p):
    return p.stk_push(amount_kes=1900, phone="254708374149", account_ref="SC-ABC123XYZ9",
                      description="Sinema ticket", callback_url="https://x.example/cb/secret")


def test_push_accepted_and_request_shape(monkeypatch):
    p, seen = provider(lambda r: httpx.Response(200, json={
        "MerchantRequestID": "2654-4b64", "CheckoutRequestID": "ws_CO_1", "ResponseCode": "0",
        "ResponseDescription": "Success. Request accepted for processing"}), monkeypatch)
    res = push(p)
    assert res.kind == "accepted" and res.checkout_request_id == "ws_CO_1"
    body = json.loads(seen[-1].content)
    assert seen[-1].headers["authorization"] == "Bearer tok"
    assert body["Amount"] == 1900 and body["PartyA"] == body["PhoneNumber"] == "254708374149"
    assert body["TransactionType"] == "CustomerPayBillOnline" and body["PartyB"] == body["BusinessShortCode"] == "174379"
    assert len(body["AccountReference"]) <= 12 and len(body["TransactionDesc"]) <= 13
    assert base64.b64decode(body["Password"]).decode() == "174379pk" + body["Timestamp"]


@pytest.mark.parametrize("status, reply, kind", [
    (500, {"errorCode": "500.001.1001", "errorMessage": "Unable to lock subscriber, a transaction is already in process for the current subscriber"}, "rejected"),
    (400, {"errorCode": "400.002.02", "errorMessage": "Bad Request - Invalid BusinessShortCode"}, "rejected"),
    (500, {"errorCode": "500.003.02", "errorMessage": "System is busy. Please try again in few minutes."}, "rejected"),
    (500, {"errorCode": "500.003.1001", "errorMessage": "Internal Server Error"}, "ambiguous"),
    (502, None, "ambiguous"),
])
def test_push_errors(monkeypatch, status, reply, kind):
    p, _ = provider(lambda r: httpx.Response(status, json=reply) if reply else httpx.Response(status, text="<html>bad gateway</html>"), monkeypatch)
    assert push(p).kind == kind


def test_push_timeout_is_ambiguous_but_connect_error_is_not(monkeypatch):
    def timeout(r):
        raise httpx.ReadTimeout("slow", request=r)

    def refused(r):
        raise httpx.ConnectError("refused", request=r)

    assert push(provider(timeout, monkeypatch)[0]).kind == "ambiguous"
    assert push(provider(refused, monkeypatch)[0]).kind == "rejected"


def test_expired_token_is_refreshed_once(monkeypatch):
    calls = []

    def handler(r):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(404, json={"errorCode": "404.001.03", "errorMessage": "Invalid Access Token"})
        return httpx.Response(200, json={"MerchantRequestID": "m", "CheckoutRequestID": "ws_CO_2", "ResponseCode": "0"})

    assert push(provider(handler, monkeypatch)[0]).kind == "accepted" and len(calls) == 2


@pytest.mark.parametrize("status, reply, expected", [
    (200, {"ResponseCode": "0", "MerchantRequestID": "m", "CheckoutRequestID": "c", "ResultCode": "0", "ResultDesc": "The service request is processed successfully."}, ("final", 0)),
    (200, {"ResponseCode": "0", "ResultCode": "1032", "ResultDesc": "Request canceled by the user"}, ("final", 1032)),
    (500, {"requestId": "r", "errorCode": "500.001.1001", "errorMessage": "The transaction is being processed"}, ("unknown", None)),
    # Seen in the live sandbox (11 Dec 2026): a ResultCode that is NOT final. 1032 or 1037 followed seconds later.
    (200, {"ResponseCode": "0", "ResponseDescription": "The service request has been accepted successfully", "MerchantRequestID": "m",
           "CheckoutRequestID": "c", "ResultCode": "4999", "ResultDesc": "The transaction is still under processing"}, ("unknown", None)),
    (503, None, ("unknown", None)),
])
def test_query_mapping(monkeypatch, status, reply, expected):
    p, _ = provider(lambda r: httpx.Response(status, json=reply) if reply else httpx.Response(status, text="down"), monkeypatch)
    q = p.query("ws_CO_x")
    assert (q.kind, q.result_code) == expected


def test_production_url_is_refused(monkeypatch):
    monkeypatch.setattr(settings, "daraja_base_url", "https://api.safaricom.co.ke")
    with pytest.raises(RuntimeError):
        daraja.DarajaProvider()


def test_daraja_needs_a_public_https_callback_address(monkeypatch):
    """Daraja answers 400.002.02 Invalid CallBackURL for localhost or http, so refuse to start like that."""
    monkeypatch.setattr(settings, "payment_provider", "daraja")
    monkeypatch.setattr(settings, "public_base_url", "http://localhost:8100")
    with pytest.raises(RuntimeError, match="public https"):
        settings.check()
    monkeypatch.setattr(settings, "public_base_url", "https://example.trycloudflare.com")
    settings.check()
