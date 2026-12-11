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
3. Check how the sandbox behaves (the push and repeated status queries). No tunnel is needed for this:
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

## What the live sandbox did (11 December 2026)

Run with `scripts/daraja_sandbox_check.py`: one KES 1 push to Safaricom's sandbox test number (254708374149), then a status query every 5 seconds. Five pushes in total.

- **Sign-in and push work.** The access token was issued and every push was accepted (`ResponseCode 0`).
- **The callback address must be public HTTPS.** With `http://localhost:8100/...` Daraja refused the push with `400.002.02 Invalid CallBackURL`. The API now refuses to start with `SC_PAYMENT_PROVIDER=daraja` unless `SC_PUBLIC_BASE_URL` is `https://`.
- **ResultCode 4999 is not a result.** Three runs out of five answered the first query (7 to 9 s after the push) with `4999 "The transaction is still under processing"`. A final code followed 7 to 11 s later. The provider used to treat every ResultCode as final, so it would have failed those payments while they were still going through. It now treats 4999 as "not known yet" and keeps asking; there's a test with the exact sandbox reply.
- **The test number never pays.** Final answers were `1032 "Request Cancelled by user."` and `1037 "DS timeout user cannot be reached."`, between 10 and 19 s after the push. So the success path, including a success confirmed by query, has still only been run against the mock.
- **No `500.001.1001` reply was seen** in these runs. It is still handled as "unknown" in case it appears.

### End to end through the API, with a tunnel

One booking was made through the API with the provider set to `daraja` and a Cloudflare quick tunnel as `SC_PUBLIC_BASE_URL`: hold one seat, add the customer with the sandbox test number, pay, and poll the payment status like the checkout page does.

- **The callback arrived through the tunnel**, 12 s after the push, from a Safaricom address, on the secret callback path. It was logged (`callback`), then applied: the attempt became `cancelled` (1032), and the order went back to `held` so the customer could try again. No status query was needed.
- The customer saw "You cancelled the M-Pesa request. Nothing was charged. You can try again." 15 s after paying.
- The phone number in the event log is masked (`2547*****149`).

Still unknown: what a **successful** sandbox payment looks like, since Safaricom's test number never pays. Don't try your own number without checking first: some developers report that the sandbox sends a real prompt to a real Safaricom number.
