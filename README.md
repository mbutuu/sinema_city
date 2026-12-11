# Sinema City (concept prototype)

**Demo: no real tickets are sold.** Sinema City is an invented brand. This is a concept prototype of a mobile-first cinema booking site with M-Pesa payments. It is not an official site of any real cinema. Every page is marked `noindex`. Payments use only a mock provider and the Daraja **sandbox**.

Film data and images come from TMDB, for non-commercial use only. This product uses the TMDB API but is not endorsed or certified by TMDB.

## What's in it

- **Customer site** (`web/`, Next.js): films and times by cinema, seat picking, an 8-minute seat hold, checkout with an M-Pesa prompt, and a QR ticket.
- **API** (`api/`, FastAPI + SQLAlchemy + Alembic, Postgres): bookings, payments and admin.
- **Background job** (`python -m app.jobs.reconcile`): settles payments that had no callback, releases expired holds, and deletes personal data 30 days after each screening.
- **Admin** (`/admin`): box office sales (cash or M-Pesa), door check-in with a QR scanner, bookings search, refunds, the "Needs attention" queue, and films and shows.

The two rules everything is built around:
1. **A seat is never sold twice.** Postgres enforces it with `UNIQUE (showtime_id, seat_id)` on `seat_claims`. Every sale goes through `claim_seats`, website and box office alike.
2. **No payment is ever lost.** Every M-Pesa message is logged before it is used. A success callback is only trusted once a status query confirms it. Money that arrives after the seats were released becomes a refund owed and shows up in admin.

Design notes are in [docs/PLAN.md](docs/PLAN.md), payments in [docs/PAYMENTS.md](docs/PAYMENTS.md), performance in [docs/LIGHTHOUSE.md](docs/LIGHTHOUSE.md), and screenshots in [docs/screenshots](docs/screenshots).

The brand name, cinemas and halls live in one file: [config/brand.json](config/brand.json).

## Run it locally

You need Docker, Python 3.12+ and Node 20+.

```bash
cp .env.example .env          # development defaults work as they are
docker compose up -d db       # Postgres on localhost:5435
```

API (port 8100):

```bash
cd api
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/alembic upgrade head
.venv/bin/python -m app.seed               # demo cinemas, films and a week of shows (wipes bookings)
.venv/bin/uvicorn app.main:app --port 8100
```

Background job, in a second terminal (run only one at a time):

```bash
cd api && .venv/bin/python -m app.jobs.reconcile
```

Website (port 3130), in a third terminal:

```bash
cd web && npm install && npm run dev
```

Open http://localhost:3130. To pay with the mock, use a phone number ending in **01** for success. Other endings act out failures; the full list is in [docs/PAYMENTS.md](docs/PAYMENTS.md) and on the checkout page.

### Create an admin account

There is no sign-up page; accounts are made on the command line. You type the password; it is stored only as an argon2id hash, and must be at least 12 characters.

```bash
cd api
.venv/bin/python -m app.admin.users add --email you@example.com --name "Your Name" --role admin
.venv/bin/python -m app.admin.users list
.venv/bin/python -m app.admin.users set-password --email you@example.com
.venv/bin/python -m app.admin.users deactivate --email you@example.com
```

Roles:
- **admin** (shown as "Manager"): everything, including films, shows, prices, refunds, and full customer phone numbers.
- **staff**: box office, check-in, bookings with masked contact details, and "Needs attention".

Then sign in at http://localhost:3130/admin.

### At the door

Open **Check-in** on a phone and choose the cinema. **Scan with camera** uses the browser's built-in QR reader where there is one (Chrome on Android), and jsQR otherwise. Typing the booking code (`SC-XXXXXX`) always works too.

- A ticket is admitted once. Later scans say when it was admitted and by whom. The database rejects a second check-in even if two scanners race.
- A ticket for another cinema or another time asks first. **Admit anyway** is recorded against the staff member.

Browsers only allow the camera on `https://` or `localhost`. On a phone over the local network, use a tunnel or type the codes.

## Tests

```bash
docker compose exec db createdb -U sinema sinema_test    # once
cd api && .venv/bin/pytest -q                            # API: 155 tests, about 2 minutes
```

The API tests include concurrency races against a live server:
- 20 buyers want one seat.
- Box office terminals and phones race for one seat.
- 20 scanners scan one ticket.
- Duplicate and out-of-order M-Pesa callbacks arrive.

Browser tests run on a production build (port 3131) in a 360 px "cheap Android" profile. They need two admin accounts whose passwords live only in a gitignored file:

```bash
cd /path/to/sinema_city && umask 077 && : > e2e-admin.env.local
for role in admin staff; do
  pw=$(api/.venv/bin/python -c "import secrets; print(secrets.token_urlsafe(18))")
  (cd api && printf '%s' "$pw" | .venv/bin/python -m app.admin.users add --email "e2e-$role@example.com" \
     --name "E2E $([ $role = admin ] && echo Manager || echo Door)" --role $role --password-stdin --replace)
  U=$(echo $role | tr a-z A-Z); printf 'SC_E2E_%s_EMAIL=e2e-%s@example.com\nSC_E2E_%s_PASSWORD=%s\n' $U $role $U "$pw" >> e2e-admin.env.local
done
cd web && npx playwright install chromium && npx playwright test
```

## Security and privacy

- **Never commit `.env` or `e2e-admin.env.local`.** Both are gitignored. Outside development the API refuses to start with the default secrets or the mock payment provider, and it never accepts the Daraja production URL.
- **Admin sign-in:**
  - argon2id hashes and server-side sessions (only a hash of the token is stored).
  - The cookie is `httpOnly`, `SameSite=Strict`, and `Secure` outside development.
  - Every admin change must come from our own site (`Origin` check). Extra allowed sites go in `SC_ADMIN_EXTRA_ORIGINS`.
  - Failed sign-ins are limited to 5 per account and 20 per address every 15 minutes. Successful sign-ins don't count.
- **Rate limits** apply to seat holds and payment endpoints, stored in Postgres (no Redis).
- **Data collected:** name, phone, and optionally email, only to send the ticket and any refund. Logs and payment events keep phone numbers masked. Staff see masked contact details; only managers see the full number, in the booking view.
- **30-day wipe:** 30 days after the screening, the background job deletes name, phone and email. It keeps bookings that are still owed a refund until the refund is recorded. A database check stops wiped data from being written back.
- **Admin action log:** every admin action is recorded in `admin_actions`, which can't be edited or deleted.

## Daraja sandbox

The sandbox needs your own app keys from developer.safaricom.co.ke, plus a public HTTPS tunnel for callbacks. The steps are in [docs/PAYMENTS.md](docs/PAYMENTS.md#daraja-sandbox-what-you-need-to-do).

To check the sandbox without the site:

```bash
cd api && .venv/bin/python ../scripts/daraja_sandbox_check.py
```

## Checked by hand

- **On a real Android phone** (through a Cloudflare quick tunnel, 11 Dec 2026): pinch-zoom on the seat map, and camera scanning at check-in. The browser tests cover typed booking codes; the camera itself is not covered by any automated test.

## Not proven yet

- **A successful Daraja sandbox payment.** The sandbox works end to end for failures, including callbacks through a tunnel (see [docs/PAYMENTS.md](docs/PAYMENTS.md#what-the-live-sandbox-did-11-december-2026)). Safaricom's test number never pays, so success has only been run against the mock.
- **Lighthouse ≥ 90 on mobile:** reached only with 1× CPU throttling on this slow machine. See [docs/LIGHTHOUSE.md](docs/LIGHTHOUSE.md).
- **Production hosting** (HTTPS, an image CDN instead of the built-in TMDB proxy, backups) is out of scope for the prototype.
