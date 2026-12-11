"""Payments: attempts, append-only event log, admin alerts, email outbox, dev mock state.

Database-enforced:
- At most one live STK push per order (partial unique index).
- Idempotency: UNIQUE (order_id, idempotency_key).
- CheckoutRequestID and M-Pesa receipt are unique.
- payment_events cannot be updated or deleted.

Revision ID: 0002
Revises: 0001
"""
from alembic import op

revision = "0002"
down_revision = "0001"

UPGRADE = r"""
CREATE TYPE payment_provider AS ENUM ('mock', 'daraja', 'cash');
CREATE TYPE attempt_status AS ENUM
    ('initiating', 'pending', 'unknown', 'succeeded', 'failed', 'cancelled', 'timed_out');

ALTER TABLE orders ADD COLUMN ticket_issued_at timestamptz;

CREATE TABLE payment_attempts (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id             uuid NOT NULL REFERENCES orders ON DELETE CASCADE,
    provider             payment_provider NOT NULL,
    idempotency_key      text NOT NULL CHECK (char_length(idempotency_key) BETWEEN 8 AND 64),
    amount_kes           int  NOT NULL CHECK (amount_kes > 0),
    phone_e164           text CHECK (phone_e164 ~ '^254[17][0-9]{8}$'),
    merchant_request_id  text,
    checkout_request_id  text UNIQUE,
    mpesa_receipt        text UNIQUE,
    status               attempt_status NOT NULL DEFAULT 'initiating',
    result_code          int,
    result_desc          text,
    callback_result_code int,          -- what the callback said (success waits for query confirmation)
    callback_amount_kes  int,
    callback_at          timestamptz,
    confirmed_via        text CHECK (confirmed_via IN ('query', 'callback_only', 'cash')),
    query_count          int NOT NULL DEFAULT 0,
    unknown_count        int NOT NULL DEFAULT 0,
    next_query_at        timestamptz,
    needs_review         boolean NOT NULL DEFAULT false,
    review_reason        text,
    needs_refund         boolean NOT NULL DEFAULT false,
    created_at           timestamptz NOT NULL DEFAULT now(),
    resolved_at          timestamptz,
    UNIQUE (order_id, idempotency_key),
    CHECK ((status IN ('initiating', 'pending', 'unknown')) = (resolved_at IS NULL))
);
-- At most one live STK push per order.
CREATE UNIQUE INDEX payment_attempts_one_live ON payment_attempts (order_id)
    WHERE status IN ('initiating', 'pending', 'unknown');
CREATE INDEX payment_attempts_due ON payment_attempts (next_query_at)
    WHERE status IN ('initiating', 'pending', 'unknown');

-- Append-only log of everything that happened to a payment. Phone numbers are masked.
CREATE TABLE payment_events (
    id                  bigserial PRIMARY KEY,
    attempt_id          uuid REFERENCES payment_attempts,
    order_id            uuid REFERENCES orders,
    kind                text NOT NULL,
    checkout_request_id text,
    payload             jsonb NOT NULL DEFAULT '{}',
    received_at         timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX payment_events_checkout_idx ON payment_events (checkout_request_id);
CREATE INDEX payment_events_order_idx ON payment_events (order_id);

CREATE FUNCTION payment_events_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'payment_events is append-only' USING ERRCODE = 'insufficient_privilege';
END $$;
CREATE TRIGGER payment_events_no_change BEFORE UPDATE OR DELETE ON payment_events
    FOR EACH ROW EXECUTE FUNCTION payment_events_append_only();

CREATE TABLE admin_alerts (
    id          bigserial PRIMARY KEY,
    order_id    uuid REFERENCES orders ON DELETE CASCADE,
    attempt_id  uuid REFERENCES payment_attempts ON DELETE CASCADE,
    kind        text NOT NULL,
    message     text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    resolved_by text
);

CREATE TABLE outbox_emails (
    id         bigserial PRIMARY KEY,
    order_id   uuid REFERENCES orders ON DELETE CASCADE,
    to_email   text NOT NULL,
    subject    text NOT NULL,
    body       text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    sent_at    timestamptz
);

-- Development only: state of the mock M-Pesa provider, shared by API and reconciler processes.
CREATE TABLE dev_mock_mpesa (
    checkout_request_id text PRIMARY KEY,
    merchant_request_id text NOT NULL,
    phone_e164          text NOT NULL,
    amount_kes          int  NOT NULL,
    scenario            text NOT NULL,
    result_code         int,
    receipt             text,
    created_at          timestamptz NOT NULL DEFAULT now()
);
"""

DOWNGRADE = r"""
DROP TABLE IF EXISTS dev_mock_mpesa, outbox_emails, admin_alerts, payment_events, payment_attempts CASCADE;
DROP FUNCTION IF EXISTS payment_events_append_only CASCADE;
ALTER TABLE orders DROP COLUMN IF EXISTS ticket_issued_at;
DROP TYPE IF EXISTS attempt_status, payment_provider;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
