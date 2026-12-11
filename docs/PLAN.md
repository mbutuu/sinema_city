# Sinema City: Phase 1 plan

Status: **revised after review (2026-12-10)**. Decisions are in section 8. No code has been written yet.

## 0. Facts checked before planning

| Check | Result |
|---|---|
| what2watch `movies` table (Postgres, port 5433) | Up. 319k films. **2,323** released in the last 120 days and **657** upcoming, all with poster, backdrop and runtime. Enough for Now Showing and Coming Soon. |
| Age rating in what2watch | **No certification column.** Ratings must be set by hand in the seed (see Q6). |
| Ports in use | 5433 (what2watch-db), 5434 (another project). Plan: **Postgres 5435, API 8100, web 3130**. |
| Toolchain | Node 24, Python 3.14, Docker 29. what2watch uses Next 16.4 / React 19.3, FastAPI, SQLAlchemy 2, psycopg 3, Alembic, pytest, Playwright. I'll use the same versions. |
| Brand | `logo-dark.svg`, `logo-light.svg` and `icon.svg` are present. I'll use them exactly as supplied. |
| Daraja docs | **Not checked yet.** Section 4 lists what I expect from memory, and every item is marked *to verify*. Phase 3 begins by checking the current docs and testing the sandbox. |

The export script will read what2watch through one read-only `SELECT`, using a connection string you pass as an argument. It will not read what2watch's `.env`.

## 1. Repository layout

```
sinema_city/
  config/brand.json        # name, tagline, branches, halls (one config file)
  brand/                   # supplied SVGs, untouched
  api/                     # FastAPI + SQLAlchemy + Alembic + pytest
    app/{booking,payments,catalogue,admin,tickets,jobs}/
    migrations/
    tests/                 # against real Postgres (docker, separate test DB)
  web/                     # Next.js + TS, Playwright
  scripts/export_films.py  # one-off what2watch -> seed/films.json
  seed/films.json
  docker-compose.yml       # postgres:17 on 5435 (+ mailpit optional)
  .env.example
```

## 2. Data model (PostgreSQL)

All money is `integer` KES. All times are `timestamptz` set with `now()` inside the database.

**Catalogue**
- `branches`: id, slug, name, area, timezone (`Africa/Nairobi`). Seeded from `config/brand.json`.
- `halls`: id, branch_id, name, `layout_version`.
- `seats`: id, hall_id, row_label, number, grid_x, grid_y, `seat_type` (`standard` | `premium` | `accessible`), active. Unique on (hall_id, row_label, number).
- `films`: id, tmdb_id (unique), slug, title, overview, runtime_min, genres text[], poster_path, backdrop_path, release_date, `age_rating` (KFCB: `GE`, `PG`, `16`, `18`). Every page reads the rating and runtime from this one row.
- `showtimes`: id, film_id, hall_id, starts_at, ends_at, format (`2D`/`3D`), sales_close_at. An **exclusion constraint** (btree_gist) stops two showtimes overlapping in the same hall.
- `film_prices`: (film_id, seat_type) PK, amount_kes > 0. **Prices depend on the film**, for example a big release costs more than a small one. These are the film's default prices.
- `showtime_prices`: (showtime_id, seat_type) PK, amount_kes > 0. These are copied from `film_prices` when a showtime is created, so later price changes to a film never alter showtimes already on sale. An admin can edit them per showtime (for example, a cheaper matinee). Film pages show these prices before booking starts. The price of each seat is fixed into `order_seats` at the moment of the hold.

**Booking**
- `orders`: id uuid, `public_ref` (e.g. `SC-7K3QX9`, unique), showtime_id, channel (`web` | `box_office`), `status`, total_kes, customer_name, phone_e164, email, `access_token_hash` (lets the browser manage this order), `ticket_token_hash`, hold_expires_at, payment_deadline_at, needs_review bool, checked_in_at, created_at, updated_at.
- `order_seats`: (order_id, seat_id) PK, seat_type, price_kes. A **permanent record** of what the order asked for. It survives expiry, so late success knows which seats to try to reclaim.
- **`seat_claims`**: id, showtime_id, seat_id, order_id, created_at. **UNIQUE (showtime_id, seat_id).** This is the only source of truth for whether a seat is taken. A row exists while its order is `held`, `payment_pending` or `paid`.
- `order_transitions`: (from_status, to_status) allowed pairs. A **trigger on `orders`** rejects any status change that isn't listed. The Python transition table is generated from the same list.
- A second trigger runs on the change to `paid` and checks that the order holds a claim for every row in `order_seats`. This makes it impossible, at the database level, to issue a ticket for a seat the order doesn't hold.

**Payments**
- `payment_attempts`: id, order_id, provider (`mock` | `daraja`), idempotency_key, amount_kes, phone_e164, merchant_request_id, `checkout_request_id` (UNIQUE), `mpesa_receipt` (UNIQUE), status (`initiating` | `pending` | `succeeded` | `failed` | `cancelled` | `timed_out` | `unknown`), result_code, result_desc, created_at, resolved_at.
  - UNIQUE (order_id, idempotency_key). A double-click or a refresh returns the same attempt.
  - **Partial unique index on (order_id) WHERE status IN ('initiating','pending','unknown')**. The database allows at most one live STK push per order.
- `payment_events`: **append-only** log (id, attempt_id nullable, order_id nullable, kind, checkout_request_id, payload jsonb with phone numbers masked, received_at). A trigger blocks UPDATE and DELETE. It records unmatched callbacks too.

**Admin and operations**
- `admin_users` (argon2id hash, role `admin` | `staff`), `admin_sessions` (server-side, hashed token, expiry).
- `rate_limits` (key, window_start, count). A fixed window in Postgres with an upsert. I'll measure it under load. If Postgres can't keep up, I'll show the numbers before suggesting anything else.
- `outbox_emails` (to, subject, body, sent_at). In development the sender prints to the console.

## 3. Order state machine

```
held ──► payment_pending ──► paid ──► refund_required ──► refunded
 │  ▲          │  │                        ▲
 │  └──────────┘  │                        │
 ▼   (attempt     ▼                        │
expired  failed,  failed ──(late success)──┤
 │       hold ok)                          │
 └──────────(late success, seats taken)────┘
 expired/failed ──(late success, seats free)──► paid
```

| From → To | When |
|---|---|
| held → payment_pending | The provider accepted the STK push. |
| held → paid | Box office cash sale only (same claim function, no STK). |
| held → expired | The 8-minute hold ran out with no live payment attempt. |
| payment_pending → held | The attempt failed for certain (cancelled, wrong PIN, timeout, insufficient funds) **and** the hold still has time left. The customer can retry. |
| payment_pending → paid | Success confirmed, with amount and IDs matching. |
| payment_pending → failed | The attempt failed for certain and the hold has run out, or the retry limit (3) was reached. The seats are released. |
| payment_pending → expired | The **hard limit** was reached with the result still unknown. Seats are released and `needs_review` is set. |
| expired → paid, failed → paid | Late success, and all original seats could be reclaimed. |
| expired → refund_required, failed → refund_required | Late success, but at least one seat is taken. The admin is alerted and the customer is emailed. |
| paid → refund_required | Admin action (for example, a cancelled screening). |
| refund_required → refunded | Admin records the refund reference. |

Every other transition is rejected by the database trigger, and a test covers each disallowed pair.

**Timings (server and database time only):**
- The hold lasts 8 minutes from creation (`hold_expires_at = now() + 8 min`).
- While a payment is unresolved the seats are kept past `hold_expires_at`, up to a **hard limit of 10 minutes from hold creation** (the 8-minute hold plus 2 minutes' grace for a payment in progress). After that the outcome is "expired, needs review" (Q2).
- The browser countdown uses a `seconds_left` value that the server calculates, never the phone's own clock.

## 4. Seat claiming and payment flow

**`claim_seats(showtime_id, seat_ids, order=None)`** is the only way to take seats. The web hold, the "change seats" action, box office sales and late-success reclaim all call it. It runs one transaction:

1. Validate the request: 1 to 8 seats, no duplicates, every seat belongs to the showtime's hall and is active, and sales are still open.
2. Clear expired claims for this showtime in the same transaction: lock the stale `held` orders (and `payment_pending` orders past the hard limit) with `FOR UPDATE SKIP LOCKED`, ordered by id, delete their claims, and move them to `expired`.
3. Insert the order (or reuse it when changing seats), then `INSERT INTO seat_claims ... ON CONFLICT DO NOTHING RETURNING seat_id`, **sorted by seat_id** so concurrent claims lock in the same order.
4. If fewer rows come back than were requested, roll back and report **which seats were taken** (HTTP 409).
5. On deadlock or serialization failure (`40P01`/`40001`), retry up to 3 times with jitter, then return a clear "busy, try again" (HTTP 503). An unhandled deadlock never reaches the user.

**Payment (one provider interface; the `mock` and `daraja` adapters both implement it):**
1. `POST /orders/{id}/payments {idempotency_key}`: the server rate-limits the request and checks the order is `held` with a phone number. Then, **in one transaction**, it inserts the attempt as `initiating`. The partial unique index rejects a second live attempt. The amount comes from `orders.total_kes`.
2. After that commits, the server calls STK push and saves `MerchantRequestID` and `CheckoutRequestID`. The attempt becomes `pending` and the order `payment_pending`.
3. **If the callback arrives before step 2 has saved its IDs**, the callback handler stores it in `payment_events` and replies 200. Step 2 then checks for an unmatched event and applies it. The reconciler applies any that are left.
4. **Callback** at `POST /api/payments/mpesa/callback/{CALLBACK_SECRET}`. The handler logs the event first. It then requires the `CheckoutRequestID` and `MerchantRequestID` to match an attempt, and the amount to equal the attempt's amount; a mismatch gets `needs_review`, never `paid`. It applies the change with `SELECT ... FOR UPDATE`. A second or out-of-order callback finds the attempt already resolved and changes nothing (the event is still logged).
5. **Confirmation** (Q3): after a matching success callback, query the transaction status before marking the order paid, or mark it paid and confirm afterwards.
6. **Reconciler**: a separate process (`python -m app.jobs.reconcile`, its own compose service) loops every 15 s under a Postgres advisory lock. It sends an STK Query for any attempt pending longer than about 60 s with no callback. A definite code updates the attempt. "Still processing", HTTP errors and unexpected codes count as **`unknown`**, never as failed. The order stays pending and is flagged for review. The reconciler also clears expired holds; claim_seats clears them anyway, so this is only housekeeping.
7. **Late success** on an `expired` or `failed` order: in one transaction, call `claim_seats` with the original `order_seats`, all or nothing. If every seat is reclaimed the order becomes `paid`. Otherwise it becomes `refund_required`, an admin alert row and a customer email are created, and the ticket page explains the refund.

**Daraja, to verify in Phase 3:** the OAuth token endpoint, the STK push endpoint and its password (`base64(shortcode + passkey + timestamp)`), the STK query endpoint, the callback body shape (`Body.stkCallback`), and the result codes (0 success, 1032 cancelled, 1037 unreachable or timeout, 1 insufficient funds, 2001 wrong PIN). Also: the "transaction is being processed" errors from the query, whether Safaricom publishes callback source IPs, and whether the sandbox query is reliable enough to use for confirmation. Callbacks need a public HTTPS URL; in Phase 3 I'll explain the `cloudflared` quick tunnel or `ngrok`.

## 5. API

Public routes (an order is accessed with its `access_token`, which is returned when the hold is created and kept in an httpOnly cookie scoped to that order):

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/branches` | Branch list (from config). |
| GET | `/api/films?branch=&status=now\|soon` | Home lists. |
| GET | `/api/films/{slug}?branch=` | Film detail, with showtimes grouped by date and price from. |
| GET | `/api/showtimes/{id}` | Hall layout, seat types, prices. |
| GET | `/api/showtimes/{id}/availability` | Seat states. Polled every 5 s with an ETag. |
| POST | `/api/orders` | Hold seats (`claim_seats`). Returns order, total and seconds_left. |
| PUT | `/api/orders/{id}/seats` | Change seats in one transaction (`claim_seats`). |
| GET | `/api/orders/{id}` | Status, seconds_left, current attempt. |
| PATCH | `/api/orders/{id}/customer` | Name, phone (normalised to 2547…/2541…), email. |
| POST | `/api/orders/{id}/payments` | Start STK push (needs an idempotency key). |
| DELETE | `/api/orders/{id}` | Release the hold. |
| GET | `/api/tickets/{token}` | Ticket, QR and booking reference. |
| POST | `/api/payments/mpesa/callback/{secret}` | Daraja callback. |
| POST | `/api/dev/mock-mpesa/{checkout_id}` | **Development only.** Simulates success, cancel, timeout, wrong amount, no callback, late or duplicate callbacks. |

Admin routes (session cookie, CSRF origin check, login rate limit): `login`, `logout` and `me`; CRUD for films and showtimes; `GET bookings`; `GET payments/review` (refund_required, unknown, unmatched callbacks, amount mismatch); `POST orders/{id}/refunded`; `POST box-office/sale` (calls `claim_seats`, then a cash payment or STK push); `POST checkin` (`UPDATE ... SET checked_in_at = now() WHERE checked_in_at IS NULL AND status='paid' RETURNING`, so a second scan returns "already admitted at 19:42"); `GET orders/{id}/events`.

## 6. Web routes (poster to payment in 4 screens)

1. `/films/[slug]`: film, showtime and price.
2. `/book/[showtimeId]`: seat map with a sticky bar.
3. `/checkout/[orderId]`: details and M-Pesa.
4. `/t/[token]`: ticket.

Also `/` (home) and `/admin/*`.

The branch and date are kept in a cookie and in the URL, and shown in the header. The current seat selection is also kept in `sessionStorage`, so going back never loses it.

Fonts: `next/font` self-hosts Anton and Inter, which are served from our own origin. Posters come from the TMDB CDN at `w342` or `w500`, with the attribution in the footer. Every page has `noindex` and the "Demo: no real tickets are sold" banner.

## 7. Tests (real Postgres, separate test database)

- 50 concurrent claims for one seat, using real connections in threads or an asyncio pool: **exactly one** succeeds, 49 receive a 409 naming that seat, and there are no 5xx errors.
- Overlapping multi-seat requests (for example A+B+C against C+D+E against E+F), repeated 200 times with random order: no partial orders, and every 409 lists the right seats. No deadlock escapes (I count retries and report them).
- Holds expire using database time. I'll test with a time offset, not by sleeping or by setting the clock.
- Payments: a duplicate callback; a callback before the STK response is saved; a wrong amount; no callback (the reconciler handles it); an unknown query result (stays pending and is flagged); late success with the seat free and with it taken; a double-click on Pay (concurrent requests with the same idempotency key, and with different keys); every disallowed transition.
- One Playwright run of the full flow at 360 px using the mock provider.

## 8. Decisions (answered 2026-12-10)

1. **Prices vary by film.** Each film has its own prices per seat type (`film_prices`), which are copied to its showtimes and can be edited per showtime. The seed has invented price tiers (for example KES 600–1,500). There is no booking fee.
2. **Hard limit: 10 minutes** from hold creation, after which an unresolved payment is "expired, needs review".
3. **Callback trust:** mark an order paid only after an STK Query confirms success. If the sandbox query returns "unknown" twice, fall back to a callback with matching IDs and amount, and flag the order for review.
4. **One QR per order.**
5. **Sales close 15 minutes after the start time.**
6. **Age ratings:** invented KFCB ratings, set by hand in the seed and labelled as demo data.
7. **Box office: cash or M-Pesa STK (option B).** Both use `claim_seats`. Cash is recorded as a `payment_attempts` row (provider `cash`, with the staff user id). The database allows `held → paid` only for `channel = box_office` with a cash attempt.
8. **Refunds** are marked by hand in admin with a reference.
9. **Branches:** Garden City, Two Rivers, Sarit and The Junction. These are real Nairobi malls, used only as location names in `config/brand.json`. No other cinema's name, logo or copy appears anywhere.
10. **Personal data:** phone numbers and emails are wiped 30 days after the screening.
