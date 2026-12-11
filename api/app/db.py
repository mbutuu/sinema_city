from sqlalchemy import create_engine

from app.config import settings

# READ COMMITTED (the default) is deliberate: correctness of seat claims comes from the
# UNIQUE (showtime_id, seat_id) constraint, not from isolation level.
engine = create_engine(settings.database_url, pool_size=20, max_overflow=40, pool_pre_ping=True)
