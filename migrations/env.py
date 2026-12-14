from alembic import context
from sqlalchemy import create_engine

from delivery.db import connect

engine = create_engine("postgresql+psycopg2://", creator=connect)
with engine.connect() as connection:
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()
