"""Mock M-Pesa provider (development and tests). Behaviour is picked by the phone number's
last two digits, so every payment state can be shown in the UI without a real phone:

  ..01 (and anything not listed) success        ..07 callback with the wrong amount
  ..02 customer cancels (1032)                  ..08 push rejected: subscriber locked
  ..03 prompt times out (1037)                  ..09 push ambiguous: connection timed out
  ..04 insufficient funds (1)                   ..10 success callback sent twice
  ..05 success, but no callback ever arrives    ..11 success, callback 40 s late
  ..06 no callback, status query never answers

State lives in the dev_mock_mpesa table so the API and reconciler processes share it.
"""

import logging
import secrets
import threading
import time

import httpx
from sqlalchemy import text

from app.config import settings
from app.db import engine
from app.payments.provider import PushResult, QueryResult

log = logging.getLogger(__name__)

SCENARIOS = {
    "01": "success", "02": "cancel", "03": "timeout", "04": "insufficient", "05": "no_callback_success",
    "06": "no_callback_unknown", "07": "wrong_amount", "08": "push_rejected", "09": "push_ambiguous",
    "10": "duplicate_callback", "11": "slow_success",
}
RESULT = {"success": 0, "cancel": 1032, "timeout": 1037, "insufficient": 1, "no_callback_success": 0,
          "wrong_amount": 0, "duplicate_callback": 0, "slow_success": 0}
DESCRIPTION = {0: "The service request is processed successfully.", 1032: "Request cancelled by user",
               1037: "DS timeout user cannot be reached", 1: "The balance is insufficient for the transaction."}


def scenario_for(phone: str) -> str:
    return SCENARIOS.get(phone[-2:], "success")


def build_callback(merchant_id: str, checkout_id: str, result_code: int, amount_kes: int | None = None,
                   receipt: str | None = None, phone: str | None = None) -> dict:
    """A callback body shaped like the Daraja docs' samples."""
    cb = {"MerchantRequestID": merchant_id, "CheckoutRequestID": checkout_id, "ResultCode": result_code,
          "ResultDesc": DESCRIPTION.get(result_code, "Failed")}
    if result_code == 0:
        cb["CallbackMetadata"] = {"Item": [
            {"Name": "Amount", "Value": float(amount_kes)},
            {"Name": "MpesaReceiptNumber", "Value": receipt},
            {"Name": "TransactionDate", "Value": int(time.strftime("%Y%m%d%H%M%S"))},
            {"Name": "PhoneNumber", "Value": int(phone) if phone else 254708374149},
        ]}
    return {"Body": {"stkCallback": cb}}


class MockProvider:
    name = "mock"

    def stk_push(self, *, amount_kes, phone, account_ref, description, callback_url) -> PushResult:
        scenario = scenario_for(phone)
        if scenario == "push_rejected":
            return PushResult("rejected", code="500.001.1001",
                              message="Unable to lock subscriber, a transaction is already in process for the current subscriber")
        mid = f"mock-{secrets.token_hex(6)}"
        cid = f"ws_CO_MOCK_{secrets.token_hex(10)}"
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO dev_mock_mpesa (checkout_request_id, merchant_request_id, phone_e164, amount_kes, scenario) "
                              "VALUES (:c, :m, :p, :a, :s)"), {"c": cid, "m": mid, "p": phone, "a": amount_kes, "s": scenario})
        if scenario == "push_ambiguous":
            return PushResult("ambiguous", message="timed out waiting for the provider")
        if settings.mock_auto_callback and scenario not in ("no_callback_success", "no_callback_unknown"):
            delay = 40.0 if scenario == "slow_success" else settings.mock_callback_delay_s
            threading.Timer(delay, self._post_callbacks, args=(cid, callback_url)).start()
        return PushResult("accepted", merchant_request_id=mid, checkout_request_id=cid, code="0",
                          message="Success. Request accepted for processing")

    def resolve(self, checkout_id: str) -> dict | None:
        res = self.resolve_with_scenario(checkout_id)
        return res[0] if res else None

    def resolve_with_scenario(self, checkout_id: str) -> tuple[dict, str] | None:
        """Decide the outcome (as the phone would) and return the callback body to send."""
        with engine.begin() as conn:
            row = conn.execute(text("SELECT * FROM dev_mock_mpesa WHERE checkout_request_id = :c FOR UPDATE"),
                               {"c": checkout_id}).mappings().first()
            if row is None or row["scenario"] == "no_callback_unknown":
                return None
            code = RESULT[row["scenario"]]
            receipt = row["receipt"] or (f"MCK{secrets.token_hex(4).upper()}" if code == 0 else None)
            conn.execute(text("UPDATE dev_mock_mpesa SET result_code = :r, receipt = :rc WHERE checkout_request_id = :c"),
                         {"r": code, "rc": receipt, "c": checkout_id})
        amount = row["amount_kes"] - 1 if row["scenario"] == "wrong_amount" else row["amount_kes"]
        return build_callback(row["merchant_request_id"], checkout_id, code, amount, receipt, row["phone_e164"]), row["scenario"]

    def _post_callbacks(self, checkout_id: str, url: str) -> None:
        res = self.resolve_with_scenario(checkout_id)
        if res is None:
            return
        body, scenario = res
        for _ in range(2 if scenario == "duplicate_callback" else 1):
            try:
                httpx.post(url, json=body, timeout=10)
            except httpx.HTTPError as exc:  # like Safaricom: we just don't get our callback
                log.warning("mock callback delivery failed: %s", exc)

    def query(self, checkout_request_id: str) -> QueryResult:
        with engine.begin() as conn:
            row = conn.execute(text("SELECT scenario, result_code FROM dev_mock_mpesa WHERE checkout_request_id = :c"),
                               {"c": checkout_request_id}).first()
        if row is None or row.scenario == "no_callback_unknown":
            return QueryResult("unknown", description="The transaction is being processed")
        if row.result_code is None:
            if row.scenario == "no_callback_success":
                self.resolve(checkout_request_id)
                return QueryResult("final", 0, DESCRIPTION[0])
            return QueryResult("unknown", description="The transaction is being processed")
        return QueryResult("final", row.result_code, DESCRIPTION.get(row.result_code, "Failed"))
