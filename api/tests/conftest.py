import os

# Point the app at the test database before anything imports app.config.
os.environ["SC_DATABASE_URL"] = os.environ.get(
    "SC_TEST_DATABASE_URL", "postgresql+psycopg://sinema:sinema@localhost:5435/sinema_test"
)
os.environ["SC_RATE_LIMITS"] = "false"  # rate limits have their own test
os.environ["SC_MOCK_AUTO_CALLBACK"] = "false"  # tests deliver mock callbacks explicitly
os.environ["SC_PAYMENT_PROVIDER"] = "mock"
os.environ["SC_ENV"] = "development"

import socket  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402

import pytest  # noqa: E402
import uvicorn  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.config import settings  # noqa: E402
from app.db import engine  # noqa: E402

API_DIR = os.path.dirname(os.path.dirname(__file__))


@pytest.fixture(scope="session", autouse=True)
def schema():
    """The real migration, not create_all: the triggers and constraints are what we test."""
    cfg = Config(os.path.join(API_DIR, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(API_DIR, "migrations"))
    cfg.attributes["url"] = settings.database_url
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    yield


@pytest.fixture(autouse=True)
def clean():
    yield
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE dev_mock_mpesa, outbox_emails, admin_alerts, payment_events, payment_attempts, seat_claims, order_seats, orders, showtime_prices, showtimes, film_prices, "
                "films, seats, halls, branches, rate_limits, admin_actions, admin_sessions, admin_users RESTART IDENTITY CASCADE"
            )
        )


@pytest.fixture
def world():
    """One branch, two halls (rows A-B x 10 seats; row B premium), one film, one showtime each."""
    with engine.begin() as conn:
        b = conn.execute(text("INSERT INTO branches (slug, name, area) VALUES ('t', 'Test', 'Here') RETURNING id")).scalar_one()
        halls = []
        for name in ("H1", "H2"):
            h = conn.execute(text("INSERT INTO halls (branch_id, name) VALUES (:b, :n) RETURNING id"), {"b": b, "n": name}).scalar_one()
            for y, row in enumerate("AB"):
                for n in range(1, 11):
                    conn.execute(
                        text("INSERT INTO seats (hall_id, row_label, number, grid_x, grid_y, seat_type) VALUES (:h, :r, :n, :n, :y, CAST(:t AS seat_type))"),
                        {"h": h, "r": row, "n": n, "y": y, "t": "premium" if row == "B" else "standard"},
                    )
            halls.append(h)
        f = conn.execute(
            text("INSERT INTO films (slug, title, runtime_min, age_rating) VALUES ('f', 'Film', 100, 'PG') RETURNING id")
        ).scalar_one()
        conn.execute(text("INSERT INTO film_prices VALUES (:f, 'standard', 700), (:f, 'premium', 1200)"), {"f": f})
        start = datetime.now(timezone.utc) + timedelta(days=1)
        shows = []
        for h in halls:
            shows.append(
                conn.execute(
                    text("INSERT INTO showtimes (film_id, hall_id, starts_at, ends_at, sales_close_at) VALUES (:f, :h, :s, :e, :c) RETURNING id"),
                    {"f": f, "h": h, "s": start, "e": start + timedelta(hours=2), "c": start + timedelta(minutes=15)},
                ).scalar_one()
            )
        seats = {}
        for h in halls:
            for r in conn.execute(text("SELECT id, row_label || number AS label FROM seats WHERE hall_id = :h"), {"h": h}):
                seats[(h, r.label)] = r.id
    return {
        "film": f,
        "halls": halls,
        "showtime": shows[0],
        "other_showtime": shows[1],
        "seat": lambda label, hall=0: seats[(halls[hall], label)],
    }


@pytest.fixture(scope="session")
def live_api():
    """The real app over real HTTP, so concurrent tests go through the whole request path."""
    from app.main import app

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    t.join(5)


def run_concurrently(fn, args_list):
    """Start all calls at the same instant (barrier); return results/exceptions in order."""
    barrier = threading.Barrier(len(args_list))
    results = [None] * len(args_list)

    def worker(i, args):
        barrier.wait()
        try:
            results[i] = fn(*args)
        except BaseException as exc:  # noqa: BLE001 - we want every outcome
            results[i] = exc

    threads = [threading.Thread(target=worker, args=(i, a)) for i, a in enumerate(args_list)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    return results


def age_order(order_id, *, hold_ago_s: int = 1, deadline_ago_s: int | None = None):
    """Move an order's deadlines into the past (instead of sleeping or touching the clock)."""
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                UPDATE orders SET hold_expires_at = now() - make_interval(secs => :h),
                                  payment_deadline_at = now() - make_interval(secs => :d)
                 WHERE id = :o
                """
            ),
            {"o": order_id, "h": hold_ago_s, "d": deadline_ago_s if deadline_ago_s is not None else -600},
        )
