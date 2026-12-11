from alembic import context
from sqlalchemy import create_engine

from app.config import settings

url = context.config.attributes.get("url") or settings.database_url


def run() -> None:
    engine = create_engine(url)
    with engine.connect() as conn:
        context.configure(connection=conn, target_metadata=None, transaction_per_migration=True)
        with context.begin_transaction():
            context.run_migrations()


run()
