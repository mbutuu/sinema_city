"""Booking core: catalogue, orders, seat claims, order state machine.

The invariants that keep a seat from being sold twice live here, in the database:
- seat_claims UNIQUE (showtime_id, seat_id) is the single source of truth for "taken".
- Composite foreign keys tie each claim to its order's showtime, to the showtime's hall,
  to a seat in that hall, and to a seat the order actually asked for (order_seats).
- Claims can only be inserted for orders in a live status, and are deleted automatically
  when an order leaves a live status.
- Status changes must appear in order_transitions; anything else raises.
- Deferred checks at commit: 1..8 seats, total = sum of seat prices, and a paid order
  holds a claim for every one of its seats.

Revision ID: 0001
Revises:
"""
from alembic import op

revision = "0001"
down_revision = None

TRANSITIONS = [
    ("held", "payment_pending"),
    ("held", "paid"),  # box office cash sale only (checked in trigger)
    ("held", "expired"),
    ("payment_pending", "held"),
    ("payment_pending", "paid"),
    ("payment_pending", "failed"),
    ("payment_pending", "expired"),
    ("expired", "paid"),  # late success, seats reclaimed
    ("failed", "paid"),
    ("expired", "refund_required"),  # late success, seats taken
    ("failed", "refund_required"),
    ("paid", "refund_required"),
    ("refund_required", "refunded"),
]

UPGRADE = r"""
CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE TYPE seat_type AS ENUM ('standard', 'premium', 'accessible');
CREATE TYPE order_status AS ENUM
    ('held', 'payment_pending', 'paid', 'expired', 'failed', 'refund_required', 'refunded');
CREATE TYPE order_channel AS ENUM ('web', 'box_office');

-- ---------------------------------------------------------------- catalogue
CREATE TABLE branches (
    id    serial PRIMARY KEY,
    slug  text NOT NULL UNIQUE,
    name  text NOT NULL,
    area  text NOT NULL
);

CREATE TABLE halls (
    id        serial PRIMARY KEY,
    branch_id int  NOT NULL REFERENCES branches,
    name      text NOT NULL,
    UNIQUE (branch_id, name)
);

CREATE TABLE seats (
    id         serial PRIMARY KEY,
    hall_id    int  NOT NULL REFERENCES halls,
    row_label  text NOT NULL,
    number     int  NOT NULL CHECK (number > 0),
    grid_x     int  NOT NULL,
    grid_y     int  NOT NULL,
    seat_type  seat_type NOT NULL,
    active     boolean NOT NULL DEFAULT true,
    UNIQUE (hall_id, row_label, number),
    UNIQUE (hall_id, grid_x, grid_y),
    UNIQUE (id, hall_id)
);

CREATE TABLE films (
    id            serial PRIMARY KEY,
    tmdb_id       int UNIQUE,
    slug          text NOT NULL UNIQUE,
    title         text NOT NULL,
    overview      text NOT NULL DEFAULT '',
    runtime_min   int  NOT NULL CHECK (runtime_min BETWEEN 1 AND 600),
    genres        text[] NOT NULL DEFAULT '{}',
    poster_path   text,
    backdrop_path text,
    release_date  date,
    age_rating    text NOT NULL CHECK (age_rating IN ('GE', 'PG', '16', '18'))
);

-- Prices depend on the film; showtimes copy them when created (see trigger below).
CREATE TABLE film_prices (
    film_id    int NOT NULL REFERENCES films ON DELETE CASCADE,
    seat_type  seat_type NOT NULL,
    amount_kes int NOT NULL CHECK (amount_kes > 0 AND amount_kes <= 100000),
    PRIMARY KEY (film_id, seat_type)
);

CREATE TABLE showtimes (
    id             serial PRIMARY KEY,
    film_id        int NOT NULL REFERENCES films,
    hall_id        int NOT NULL REFERENCES halls,
    starts_at      timestamptz NOT NULL,
    ends_at        timestamptz NOT NULL,
    format         text NOT NULL DEFAULT '2D' CHECK (format IN ('2D', '3D')),
    sales_close_at timestamptz NOT NULL,
    CHECK (ends_at > starts_at),
    UNIQUE (id, hall_id),
    -- No two showtimes overlap in one hall.
    EXCLUDE USING gist (hall_id WITH =, tstzrange(starts_at, ends_at) WITH &&)
);
CREATE INDEX showtimes_starts_at_idx ON showtimes (starts_at);

CREATE TABLE showtime_prices (
    showtime_id int NOT NULL REFERENCES showtimes ON DELETE CASCADE,
    seat_type   seat_type NOT NULL,
    amount_kes  int NOT NULL CHECK (amount_kes > 0 AND amount_kes <= 100000),
    PRIMARY KEY (showtime_id, seat_type)
);

CREATE FUNCTION copy_film_prices() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO showtime_prices (showtime_id, seat_type, amount_kes)
    SELECT NEW.id, seat_type, amount_kes FROM film_prices WHERE film_id = NEW.film_id;
    RETURN NULL;
END $$;
CREATE TRIGGER showtimes_copy_prices AFTER INSERT ON showtimes
    FOR EACH ROW EXECUTE FUNCTION copy_film_prices();

-- ---------------------------------------------------------------- orders
CREATE TABLE order_transitions (
    from_status order_status NOT NULL,
    to_status   order_status NOT NULL,
    PRIMARY KEY (from_status, to_status)
);

CREATE TABLE orders (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    public_ref          text NOT NULL UNIQUE,
    showtime_id         int  NOT NULL REFERENCES showtimes,
    channel             order_channel NOT NULL DEFAULT 'web',
    status              order_status  NOT NULL DEFAULT 'held',
    total_kes           int  NOT NULL CHECK (total_kes >= 0),
    customer_name       text CHECK (char_length(customer_name) BETWEEN 1 AND 80),
    phone_e164          text CHECK (phone_e164 ~ '^254[17][0-9]{8}$'),
    email               text CHECK (char_length(email) <= 254),
    access_token_hash   bytea NOT NULL UNIQUE,
    ticket_token_hash   bytea UNIQUE,
    hold_expires_at     timestamptz NOT NULL,
    payment_deadline_at timestamptz NOT NULL,
    needs_review        boolean NOT NULL DEFAULT false,
    close_reason        text,
    checked_in_at       timestamptz,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, showtime_id),
    CHECK (payment_deadline_at >= hold_expires_at)
);
CREATE INDEX orders_showtime_status_idx ON orders (showtime_id, status);
CREATE INDEX orders_live_deadline_idx ON orders (hold_expires_at)
    WHERE status IN ('held', 'payment_pending');

-- What the order asked for, with the price fixed at hold time. Survives expiry.
CREATE TABLE order_seats (
    order_id  uuid NOT NULL REFERENCES orders ON DELETE CASCADE,
    seat_id   int  NOT NULL REFERENCES seats,
    seat_type seat_type NOT NULL,
    price_kes int  NOT NULL CHECK (price_kes > 0),
    PRIMARY KEY (order_id, seat_id)
);

-- THE source of truth for whether a seat is taken.
CREATE TABLE seat_claims (
    id          bigserial PRIMARY KEY,
    showtime_id int  NOT NULL,
    hall_id     int  NOT NULL,
    seat_id     int  NOT NULL,
    order_id    uuid NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT seat_claims_one_per_seat UNIQUE (showtime_id, seat_id),
    FOREIGN KEY (order_id, showtime_id) REFERENCES orders (id, showtime_id) ON DELETE CASCADE,
    FOREIGN KEY (order_id, seat_id) REFERENCES order_seats (order_id, seat_id) ON DELETE CASCADE,
    FOREIGN KEY (showtime_id, hall_id) REFERENCES showtimes (id, hall_id),
    FOREIGN KEY (seat_id, hall_id) REFERENCES seats (id, hall_id)
);
CREATE INDEX seat_claims_order_idx ON seat_claims (order_id);

-- New orders always start held.
CREATE FUNCTION orders_before_insert() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status <> 'held' THEN
        RAISE EXCEPTION 'new orders must start as held, not %', NEW.status
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER orders_insert_guard BEFORE INSERT ON orders
    FOR EACH ROW EXECUTE FUNCTION orders_before_insert();

-- Only listed transitions; held -> paid only at the box office.
CREATE FUNCTION orders_check_transition() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status IS DISTINCT FROM OLD.status THEN
        IF NOT EXISTS (SELECT 1 FROM order_transitions
                       WHERE from_status = OLD.status AND to_status = NEW.status) THEN
            RAISE EXCEPTION 'illegal order transition % -> %', OLD.status, NEW.status
                USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.status = 'held' AND NEW.status = 'paid' AND NEW.channel <> 'box_office' THEN
            RAISE EXCEPTION 'held -> paid is only allowed for box office sales'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    NEW.updated_at := now();
    RETURN NEW;
END $$;
CREATE TRIGGER orders_transition_guard BEFORE UPDATE ON orders
    FOR EACH ROW EXECUTE FUNCTION orders_check_transition();

-- Leaving a live status releases the seats, always.
CREATE FUNCTION orders_release_claims() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM seat_claims WHERE order_id = NEW.id;
    RETURN NULL;
END $$;
CREATE TRIGGER orders_release_on_close AFTER UPDATE OF status ON orders
    FOR EACH ROW
    WHEN (NEW.status NOT IN ('held', 'payment_pending', 'paid'))
    EXECUTE FUNCTION orders_release_claims();

-- Claims can only belong to a live order.
CREATE FUNCTION seat_claims_check_order() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE s order_status;
BEGIN
    SELECT status INTO s FROM orders WHERE id = NEW.order_id;
    IF s NOT IN ('held', 'payment_pending', 'paid') THEN
        RAISE EXCEPTION 'cannot claim a seat for an order that is %', s
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER seat_claims_live_order BEFORE INSERT OR UPDATE ON seat_claims
    FOR EACH ROW EXECUTE FUNCTION seat_claims_check_order();

-- Checked at commit: seat count, server-side total, and a paid order owns all its seats.
CREATE FUNCTION check_order_invariants(oid uuid) RETURNS void LANGUAGE plpgsql AS $$
DECLARE o orders; n_seats int; total int; n_claims int;
BEGIN
    SELECT * INTO o FROM orders WHERE id = oid;
    IF NOT FOUND THEN RETURN; END IF;
    SELECT count(*), coalesce(sum(price_kes), 0) INTO n_seats, total
        FROM order_seats WHERE order_id = oid;
    IF n_seats < 1 OR n_seats > 8 THEN
        RAISE EXCEPTION 'order % has % seats (allowed 1..8)', o.public_ref, n_seats
            USING ERRCODE = 'check_violation';
    END IF;
    IF o.total_kes <> total THEN
        RAISE EXCEPTION 'order % total % does not match seat prices %', o.public_ref, o.total_kes, total
            USING ERRCODE = 'check_violation';
    END IF;
    IF o.status = 'paid' THEN
        SELECT count(*) INTO n_claims FROM seat_claims WHERE order_id = oid;
        IF n_claims <> n_seats THEN
            RAISE EXCEPTION 'paid order % holds % of its % seats', o.public_ref, n_claims, n_seats
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
END $$;

CREATE FUNCTION orders_invariants_trg() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM check_order_invariants(NEW.id);
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER orders_invariants AFTER INSERT OR UPDATE ON orders
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION orders_invariants_trg();

CREATE FUNCTION child_invariants_trg() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM check_order_invariants(OLD.order_id);
    ELSE
        PERFORM check_order_invariants(NEW.order_id);
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER order_seats_invariants AFTER INSERT OR UPDATE OR DELETE ON order_seats
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION child_invariants_trg();
CREATE CONSTRAINT TRIGGER seat_claims_invariants AFTER DELETE ON seat_claims
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION child_invariants_trg();

-- ---------------------------------------------------------------- operations
CREATE TABLE rate_limits (
    key          text NOT NULL,
    window_start timestamptz NOT NULL,
    count        int  NOT NULL,
    PRIMARY KEY (key, window_start)
);
"""

DOWNGRADE = r"""
DROP TABLE IF EXISTS rate_limits, seat_claims, order_seats, orders, order_transitions,
    showtime_prices, showtimes, film_prices, films, seats, halls, branches CASCADE;
DROP FUNCTION IF EXISTS copy_film_prices, orders_before_insert, orders_check_transition,
    orders_release_claims, seat_claims_check_order, check_order_invariants,
    orders_invariants_trg, child_invariants_trg CASCADE;
DROP TYPE IF EXISTS order_channel, order_status, seat_type;
"""


def upgrade() -> None:
    op.execute(UPGRADE)
    values = ", ".join(f"('{a}', '{b}')" for a, b in TRANSITIONS)
    op.execute(f"INSERT INTO order_transitions (from_status, to_status) VALUES {values}")


def downgrade() -> None:
    op.execute(DOWNGRADE)
