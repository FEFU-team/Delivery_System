from alembic import op

revision = "0002_outbox"
down_revision = "0001_foundation"


def upgrade():
    op.execute("""
        CREATE TABLE outbox (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            event_id uuid NOT NULL UNIQUE,
            schema_version integer NOT NULL DEFAULT 1,
            event_type text NOT NULL,
            zone_id integer NOT NULL,
            occurred_at timestamptz NOT NULL,
            payload jsonb NOT NULL,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            published_at timestamptz
        )
    """)
    index_sql = "CREATE INDEX outbox_unpublished "
    index_sql += "ON outbox (id) WHERE published_at IS NULL"
    op.execute(index_sql)
    op.execute("""
        CREATE TABLE event_log (
            event_id uuid PRIMARY KEY,
            schema_version integer NOT NULL,
            event_type text NOT NULL,
            zone_id integer NOT NULL,
            occurred_at timestamptz NOT NULL,
            payload jsonb NOT NULL,
            received_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)


def downgrade():
    op.execute("DROP TABLE event_log")
    op.execute("DROP INDEX outbox_unpublished")
    op.execute("DROP TABLE outbox")
