"""Check how the Daraja SANDBOX actually behaves (the brief: "verify its behaviour").

Needs SC_DARAJA_CONSUMER_KEY, SC_DARAJA_CONSUMER_SECRET and SC_DARAJA_PASSKEY in .env
(sandbox app at developer.safaricom.co.ke). Sends ONE sandbox STK push of KES 1 to the
docs' sandbox test number (or the number you pass), then queries the status every 5 s for
3 minutes and prints every raw reply, so we can see what "unknown" looks like in practice.
No tunnel is needed for this check: Daraja insists on a public HTTPS CallBackURL, so without one
a placeholder (https://example.com/...) is sent and the result is read by status query instead.
Callbacks are tested separately through the tunnel.

    cd api && .venv/bin/python ../scripts/daraja_sandbox_check.py [2547XXXXXXXX]
"""

import json
import sys
import time

from app.config import settings
from app.payments.daraja import DarajaProvider


def main() -> None:
    if not settings.daraja_consumer_key:
        sys.exit("Set the SC_DARAJA_* sandbox values in .env first (see .env.example).")
    phone = sys.argv[1] if len(sys.argv) > 1 else "254708374149"
    p = DarajaProvider()
    # Daraja rejects a CallBackURL that isn't public HTTPS (400.002.02). This check reads results by status
    # query, so without a tunnel it sends a placeholder that never reaches us. Sandbox data only.
    base = settings.public_base_url.rstrip("/")
    callback = (f"{base}/api/payments/mpesa/callback/sandbox-check-ignored" if base.startswith("https://")
                else "https://example.com/sinema-city-sandbox-check")
    print("callback URL:", callback.split("/api/")[0] + ("/api/..." if "/api/" in callback else callback[len(callback.split("/api/")[0]):]))
    print("token:", "ok" if p._access_token() else "missing")
    t0 = time.monotonic()
    res = p.stk_push(amount_kes=1, phone=phone, account_ref="SC-CHECK", description="Sandbox test",
                     callback_url=callback)
    print("push:", res)
    if res.kind != "accepted":
        return
    seen = []
    while time.monotonic() - t0 < 180:
        time.sleep(5)
        r = p._post("/mpesa/stkpushquery/v1/query", p._signed() | {"CheckoutRequestID": res.checkout_request_id})
        try:
            body = r.json()
        except ValueError:
            body = {"raw": r.text[:200]}
        brief = {k: body.get(k) for k in ("ResultCode", "ResultDesc", "errorCode", "errorMessage") if body.get(k) not in (None, "")}
        print(f"{time.monotonic() - t0:6.1f}s http={r.status_code} {json.dumps(brief or body)}")
        seen.append({"t": round(time.monotonic() - t0, 1), "http": r.status_code} | brief)
        # 4999 means "still under processing" (seen in the sandbox), so keep asking.
        if body.get("ResultCode") not in (None, "") and str(body.get("ResultCode")) != "4999":
            break
    print(json.dumps({"summary": seen[-1] if seen else None, "queries": len(seen)}, indent=2))


if __name__ == "__main__":
    main()
