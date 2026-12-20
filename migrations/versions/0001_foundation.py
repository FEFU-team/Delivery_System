from alembic import op

revision = "0001_foundation"
down_revision = None


def upgrade():
    for table in ("clients", "couriers", "zones"):
        op.execute(f"""
            CREATE TABLE {table} (
                id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                name text NOT NULL CHECK (name ~ '[^[:space:]]')
            )
        """)
    op.execute("""
        CREATE TABLE shifts (
            id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            courier_id integer NOT NULL REFERENCES couriers,
            zone_id integer NOT NULL REFERENCES zones,
            opened_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            closed_at timestamptz CHECK (closed_at >= opened_at)
        )
    """)
    op.execute(
        "CREATE UNIQUE INDEX one_open_shift ON shifts(courier_id) "
        "WHERE closed_at IS NULL"
    )
    op.execute("""
        CREATE TABLE orders (
            id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            client_id integer NOT NULL REFERENCES clients,
            zone_id integer NOT NULL REFERENCES zones,
            courier_id integer REFERENCES couriers,
            address text NOT NULL CHECK (address ~ '[^[:space:]]'),
            status text NOT NULL DEFAULT 'created'
                CHECK (status IN (
                    'created','assigned','in_transit','delivered','cancelled'
                )),
            created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK (status <> 'created' OR courier_id IS NULL),
            CHECK (status NOT IN ('assigned','in_transit','delivered')
                   OR courier_id IS NOT NULL)
        )
    """)


def downgrade():
    for table in ("orders", "shifts", "zones", "couriers", "clients"):
        op.execute(f"DROP TABLE {table}")
