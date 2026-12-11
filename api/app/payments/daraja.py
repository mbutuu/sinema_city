"""Daraja (Safaricom M-Pesa Express) SANDBOX adapter.

Written against the official docs at developer.safaricom.co.ke, read on 2026-12-10:
- POST /mpesa/stkpush/v1/processrequest   (M-Pesa Express Simulate)
- POST /mpesa/stkpushquery/v1/query       (M-Pesa Express Query)
- GET  /oauth/v1/generate?grant_type=client_credentials (Basic auth; token valid ~1 hour)
- Password = base64(BusinessShortCode + Passkey + Timestamp), Timestamp YYYYMMDDHHmmss
- AccountReference max 12 chars, TransactionDesc max 13 chars
- Push errors come back as {"requestId", "errorCode", "errorMessage"}; 500.001.1001 can mean
  "Unable to lock subscriber, a transaction is already in process" (wait at least 1 minute).
- The query response carries ResultCode/ResultDesc but NO amount or receipt number.
Not in the docs, so treated defensively: any query reply without a ResultCode is "unknown", and so is
ResultCode 4999 ("still under processing", seen in the live sandbox).
"""

from __future__ import annotations

import base64
import logging
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from app.config import settings
from app.payments.provider import PushResult, QueryResult

log = logging.getLogger("daraja")
NAIROBI = ZoneInfo("Africa/Nairobi")
TOKEN_ERRORS = {"404.001.03", "400.003.01", "404.001.04"}
AMBIGUOUS_ERRORS = {"500.003.1001"}  # "Internal Server Error": we can't tell if a prompt went out


def password(shortcode: str, passkey: str, timestamp: str) -> str:
    return base64.b64encode(f"{shortcode}{passkey}{timestamp}".encode()).decode()


def timestamp(now: datetime | None = None) -> str:
    return (now or datetime.now(NAIROBI)).astimezone(NAIROBI).strftime("%Y%m%d%H%M%S")


class DarajaProvider:
    name = "daraja"
    _token: str | None = None
    _token_expires = 0.0
    _lock = threading.Lock()

    def __init__(self, client: httpx.Client | None = None):
        if "api.safaricom.co.ke" in settings.daraja_base_url:
            raise RuntimeError("sandbox only")
        self.base = settings.daraja_base_url.rstrip("/")
        self.client = client or httpx.Client(timeout=settings.daraja_timeout_s)

    # ------------------------------------------------------------------ auth
    def _access_token(self, force: bool = False) -> str:
        with DarajaProvider._lock:
            if not force and DarajaProvider._token and time.monotonic() < DarajaProvider._token_expires:
                return DarajaProvider._token
            if not (settings.daraja_consumer_key and settings.daraja_consumer_secret):
                raise RuntimeError("Daraja consumer key/secret are not set")
            r = self.client.get(
                f"{self.base}/oauth/v1/generate",
                params={"grant_type": "client_credentials"},
                auth=(settings.daraja_consumer_key, settings.daraja_consumer_secret),
            )
            r.raise_for_status()
            body = r.json()
            DarajaProvider._token = body["access_token"]
            DarajaProvider._token_expires = time.monotonic() + int(body.get("expires_in", 3599)) - 60
            return DarajaProvider._token

    def _post(self, path: str, payload: dict) -> httpx.Response:
        r = self.client.post(f"{self.base}{path}", json=payload,
                             headers={"Authorization": f"Bearer {self._access_token()}"})
        if _error_code(r) in TOKEN_ERRORS:  # token expired early: refresh once (no prompt was sent)
            r = self.client.post(f"{self.base}{path}", json=payload,
                                 headers={"Authorization": f"Bearer {self._access_token(force=True)}"})
        return r

    def _signed(self) -> dict:
        ts = timestamp()
        return {"BusinessShortCode": settings.daraja_shortcode,
                "Password": password(settings.daraja_shortcode, settings.daraja_passkey, ts), "Timestamp": ts}

    # ------------------------------------------------------------------ STK push
    def stk_push(self, *, amount_kes, phone, account_ref, description, callback_url) -> PushResult:
        payload = self._signed() | {
            "TransactionType": "CustomerPayBillOnline",
            "Amount": int(amount_kes),
            "PartyA": phone,
            "PartyB": settings.daraja_shortcode,
            "PhoneNumber": phone,
            "CallBackURL": callback_url,
            "AccountReference": account_ref[:12],
            "TransactionDesc": description[:13],
        }
        try:
            r = self._post("/mpesa/stkpush/v1/processrequest", payload)
        except httpx.ConnectError as exc:  # never reached Safaricom: no prompt
            return PushResult("rejected", code="connect_error", message=type(exc).__name__)
        except (httpx.TimeoutException, httpx.TransportError) as exc:  # may or may not have been sent
            return PushResult("ambiguous", message=type(exc).__name__)
        except RuntimeError as exc:  # missing credentials / token failure before any push
            return PushResult("rejected", code="config", message=str(exc))
        except httpx.HTTPStatusError as exc:  # token endpoint refused
            return PushResult("rejected", code=f"oauth_{exc.response.status_code}", message="could not get access token")
        try:
            body = r.json()
        except ValueError:
            return PushResult("ambiguous", code=str(r.status_code), message="unreadable reply")
        log.info("stk push reply http=%s code=%s", r.status_code, body.get("ResponseCode") or body.get("errorCode"))
        if r.status_code == 200 and str(body.get("ResponseCode")) == "0" and body.get("CheckoutRequestID"):
            return PushResult("accepted", body.get("MerchantRequestID"), body["CheckoutRequestID"], "0",
                              body.get("ResponseDescription"))
        code = body.get("errorCode") or str(body.get("ResponseCode"))
        msg = body.get("errorMessage") or body.get("ResponseDescription") or ""
        if code in AMBIGUOUS_ERRORS or (r.status_code >= 500 and not body.get("errorCode")):
            return PushResult("ambiguous", code=code, message=msg)
        return PushResult("rejected", code=code, message=msg)

    # ------------------------------------------------------------------ status query
    def query(self, checkout_request_id: str) -> QueryResult:
        try:
            r = self._post("/mpesa/stkpushquery/v1/query", self._signed() | {"CheckoutRequestID": checkout_request_id})
            body = r.json()
        except (httpx.HTTPError, ValueError, RuntimeError) as exc:
            return QueryResult("unknown", description=f"query failed: {type(exc).__name__}")
        log.info("stk query reply http=%s result=%s err=%s", r.status_code, body.get("ResultCode"), body.get("errorCode"))
        if str(body.get("ResultCode", "")).strip() in STILL_PROCESSING:
            return QueryResult("unknown", description=f"still processing: {body.get('ResultDesc', '')}"[:300])
        if body.get("ResultCode") not in (None, "") and str(body.get("ResponseCode", "0")) == "0":
            try:
                return QueryResult("final", int(body["ResultCode"]), str(body.get("ResultDesc", "")))
            except (TypeError, ValueError):
                pass
        return QueryResult("unknown", description=f"{body.get('errorCode', r.status_code)}: {body.get('errorMessage', '')}"[:300])


# Query ResultCodes that are not an outcome. 4999 "The transaction is still under processing" was seen
# in the live sandbox (11 Dec 2026), followed seconds later by the real result (1032, 1037).
STILL_PROCESSING = {"4999"}


def _error_code(r: httpx.Response) -> str | None:
    try:
        return r.json().get("errorCode")
    except ValueError:
        return None
