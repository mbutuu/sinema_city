"""Admin users and sessions, box office cash sales, check-in, refunds, personal-data wipe.

Rules the database enforces (not just the app):
- held -> paid needs a box office order AND a succeeded cash payment recorded by a staff member.
- A cash payment always names the staff member who took the money.
- An order is checked in once: checked_in_at can be set only on a paid order, and never changed after.
- refunded needs a refund reference.
- Once personal data is wiped, name, phone and email stay empty.
- admin_actions is append-only: who sold, refunded, checked in or overrode what.

Revision ID: 0003
Revises: 0002
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE TYPE admin_role AS ENUM ('admin', 'staff');

CREATE TABLE admin_users (
    id            serial PRIMARY KEY,
    email         text NOT NULL UNIQUE CHECK (email = lower(email) AND char_length(email) BETWEEN 3 AND 254),
    name          text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80),
    password_hash text NOT NULL CHECK (password_hash LIKE '$argon2id$%'),
    role          admin_role NOT NULL DEFAULT 'staff',
    active        boolean NOT NULL DEFAULT true,
    created_at    timestamptz NOT NULL DEFAULT now(),
    last_login_at timestamptz
);

-- Server-side sessions; the cookie holds a random token, the table only its hash.
CREATE TABLE admin_sessions (
    token_hash bytea PRIMARY KEY,
    admin_id   int NOT NULL REFERENCES admin_users ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL
);
CREATE INDEX admin_sessions_admin_idx ON admin_sessions (admin_id);

ALTER TABLE payment_attempts ADD COLUMN staff_id int REFERENCES admin_users;
ALTER TABLE payment_attempts ADD CONSTRAINT payment_attempts_cash_rules CHECK (
    provider <> 'cash' OR (staff_id IS NOT NULL AND status = 'succeeded' AND confirmed_via = 'cash')
);

ALTER TABLE orders
    ADD COLUMN sold_by                int REFERENCES admin_users,
    ADD COLUMN checked_in_by          int REFERENCES admin_users,
    ADD COLUMN refund_reference       text CHECK (char_length(refund_reference) BETWEEN 3 AND 64),
    ADD COLUMN refunded_at            timestamptz,
    ADD COLUMN refunded_by            int REFERENCES admin_users,
    ADD COLUMN personal_data_wiped_at timestamptz,
    ADD CONSTRAINT orders_refunded_has_reference CHECK (status <> 'refunded' OR refund_reference IS NOT NULL),
    ADD CONSTRAINT orders_checkin_by_staff CHECK ((checked_in_at IS NULL) = (checked_in_by IS NULL)),
    ADD CONSTRAINT orders_wiped_is_empty CHECK (
        personal_data_wiped_at IS NULL OR (customer_name IS NULL AND phone_e164 IS NULL AND email IS NULL)
    );
CREATE INDEX orders_public_ref_lower_idx ON orders (lower(public_ref));

-- Transition guard, now also: held -> paid needs a cash payment; check-in happens once, on a paid order.
CREATE OR REPLACE FUNCTION orders_check_transition() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status IS DISTINCT FROM OLD.status THEN
        IF NOT EXISTS (SELECT 1 FROM order_transitions
                       WHERE from_status = OLD.status AND to_status = NEW.status) THEN
            RAISE EXCEPTION 'illegal order transition % -> %', OLD.status, NEW.status
                USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.status = 'held' AND NEW.status = 'paid' THEN
            IF NEW.channel <> 'box_office' THEN
                RAISE EXCEPTION 'held -> paid is only allowed for box office sales'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF NOT EXISTS (SELECT 1 FROM payment_attempts
                           WHERE order_id = NEW.id AND provider = 'cash' AND status = 'succeeded') THEN
                RAISE EXCEPTION 'held -> paid needs a recorded cash payment'
                    USING ERRCODE = 'check_violation';
            END IF;
        END IF;
    END IF;
    IF NEW.checked_in_at IS DISTINCT FROM OLD.checked_in_at THEN
        IF OLD.checked_in_at IS NOT NULL THEN
            RAISE EXCEPTION 'order % was already checked in at %', OLD.public_ref, OLD.checked_in_at
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.status <> 'paid' THEN
            RAISE EXCEPTION 'only a paid order can be checked in (order % is %)', NEW.public_ref, NEW.status
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    NEW.updated_at := now();
    RETURN NEW;
END $$;

-- Who did what in admin. Append-only, like payment_events.
CREATE TABLE admin_actions (
    id         bigserial PRIMARY KEY,
    admin_id   int REFERENCES admin_users,
    action     text NOT NULL,
    order_id   uuid REFERENCES orders,
    detail     jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX admin_actions_order_idx ON admin_actions (order_id);
CREATE FUNCTION admin_actions_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'admin_actions is append-only' USING ERRCODE = 'insufficient_privilege';
END $$;
CREATE TRIGGER admin_actions_no_change BEFORE UPDATE OR DELETE ON admin_actions
    FOR EACH ROW EXECUTE FUNCTION admin_actions_append_only();
"""

DOWNGRADE = r"""
DROP TABLE IF EXISTS admin_actions CASCADE;
DROP FUNCTION IF EXISTS admin_actions_append_only;
CREATE OR REPLACE FUNCTION orders_check_transition() RETURNS trigger LANGUAGE plpgsql AS $$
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
DROP INDEX IF EXISTS orders_public_ref_lower_idx;
ALTER TABLE orders
    DROP CONSTRAINT IF EXISTS orders_wiped_is_empty,
    DROP CONSTRAINT IF EXISTS orders_checkin_by_staff,
    DROP CONSTRAINT IF EXISTS orders_refunded_has_reference,
    DROP COLUMN IF EXISTS personal_data_wiped_at,
    DROP COLUMN IF EXISTS refunded_by,
    DROP COLUMN IF EXISTS refunded_at,
    DROP COLUMN IF EXISTS refund_reference,
    DROP COLUMN IF EXISTS checked_in_by,
    DROP COLUMN IF EXISTS sold_by;
ALTER TABLE payment_attempts DROP CONSTRAINT IF EXISTS payment_attempts_cash_rules, DROP COLUMN IF EXISTS staff_id;
DROP TABLE IF EXISTS admin_sessions, admin_users CASCADE;
DROP TYPE IF EXISTS admin_role;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
