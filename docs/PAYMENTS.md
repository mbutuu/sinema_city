# Payments (Phase 3)

Demo: no real tickets are sold. Only the mock provider and the Daraja **sandbox** are used.

## How a payment works

1. **Pay** (`POST /api/orders/{id}/payments` with an `idempotency_key`): the server creates one attempt. The amount is the order total in KES, worked out by the server. The database allows only one live attempt per order, and repeating a key returns the same attempt. Then the STK push is sent and the order moves to `payment_pending`. Seats stay held until the payment is resolved or the 10-minute limit passes.
2. **Callback** (`POST /api/payments/mpesa/callback/{SC_CALLBACK_SECRET}`): it's logged first. It's applied only if the secret path, `CheckoutRequestID`, `MerchantRequestID` and amount all match. A failure callback resolves the attempt. A **success callback alone is not trusted**: it triggers a status query.
3. **Confirmation**: a status query that returns ResultCode 0 marks the order paid. If the query answers "unknown" twice, a matching success callback is accepted and the order is flagged for review.
4. **No callback**: after 45 s the reconciler, or the customer's own status poll, queries M-Pesa. "Unknown" is never treated as failure. Queries back off and give up only after 24 h, with an admin alert.
5. **Late success** (money arrives after the seats were released): every original seat is reclaimed, or none. If any seat is taken, the order becomes `refund_required`, an admin alert is raised and the customer is emailed.

Every step is written to `payment_events`. That table is append-only (a trigger blocks UPDATE and DELETE), and phone numbers in it are masked.

## Run it locally with the mock provider

```bash
cd api
.venv/bin/uvicorn app.main:app --port 8100     # API
.venv/bin/python -m app.jobs.reconcile         # reconciler (separate process; only one runs at a time)
```

The mock's behaviour depends on the **last two digits of the phone number**:

| Ends in | What happens |
|---|---|
| 01 (or anything not listed) | success |
| 02 | customer cancels (1032) |
| 03 | prompt times out (1037) |
| 04 | insufficient funds (1) |
| 05 | success, but no callback ever arrives (the status query finds it) |
| 06 | no callback, and the status query never answers |
| 07 | callback with the wrong amount (never marked paid) |
| 08 | push rejected: "Unable to lock subscriber" |
| 09 | push ambiguous: connection timed out |
| 10 | success callback sent twice |
| 11 | success, callback 40 s late |

In development, `POST /api/dev/mock-mpesa/{CheckoutRequestID}/deliver` makes the mock answer immediately. This route doesn't exist outside development.

## Daraja sandbox: what you need to do

I can't create the Daraja account for you, so these steps are yours:

1. Sign up at developer.safaricom.co.ke, then create a sandbox app with the **M-Pesa Express Sandbox** product.
2. Copy the Consumer Key and Consumer Secret, and the sandbox **Passkey** from the simulator's test data, into `.env` (see `.env.example`). Keep `SC_DARAJA_SHORTCODE=174379`.
3. Check how the sandbox behaves (the push and repeated status queries), and send me the output:
   ```bash
   cd api && .venv/bin/python ../scripts/daraja_sandbox_check.py
   ```

## Why the callback needs a public HTTPS tunnel

Safaricom delivers the callback by calling **your** `CallBackURL` from its servers. `localhost:8100` isn't reachable from the internet, so in development a tunnel gives the local API a temporary public HTTPS address. For example:

```bash
cloudflared tunnel --url http://localhost:8100      # prints https://<random>.trycloudflare.com
```

Put that address in `.env` as `SC_PUBLIC_BASE_URL` and set `SC_PAYMENT_PROVIDER=daraja`. Then restart the API and the reconciler. The callback URL sent to Safaricom is `SC_PUBLIC_BASE_URL/api/payments/mpesa/callback/SC_CALLBACK_SECRET`.

Things to know:
- While the tunnel is up, **the whole API is public**. Use a long random `SC_CALLBACK_SECRET` and stop the tunnel when you're done.
- The quick-tunnel address changes on every run, so update `.env` each time.
- If callbacks never arrive, the reconciler still settles payments by status query. That's the "no callback" path, and it works without the tunnel.

## Not yet verified against the live sandbox

- The exact reply when a status query is asked too early. The docs don't describe it; community posts mention `500.001.1001` "The transaction is being processed". Any reply without a `ResultCode` counts as unknown.
- Whether the sandbox query is reliable enough to confirm payments, which is decision 3 in the plan. `scripts/daraja_sandbox_check.py` will show this.
- Whether sandbox callbacks arrive through a quick tunnel.
