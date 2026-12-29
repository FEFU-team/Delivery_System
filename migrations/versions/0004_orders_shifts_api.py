from alembic import op

revision = "0004_orders_shifts_api"
down_revision = "0003_courier_matching"


def upgrade():
    op.execute("""
        ALTER TABLE clients
        ADD COLUMN phone text
            CONSTRAINT clients_phone_nonblank
                CHECK (phone IS NULL OR phone ~ '[^[:space:]]'),
        ADD COLUMN email text
            CONSTRAINT clients_email_nonblank
                CHECK (email IS NULL OR email ~ '[^[:space:]]'),
        ADD COLUMN created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
    """)
    op.execute("""
        CREATE UNIQUE INDEX clients_phone_unique
        ON clients (phone)
        WHERE phone IS NOT NULL
    """)

    op.execute("""
        ALTER TABLE couriers
        ADD COLUMN phone text
            CONSTRAINT couriers_phone_nonblank
                CHECK (phone IS NULL OR phone ~ '[^[:space:]]'),
        ADD COLUMN transport_type text NOT NULL DEFAULT 'foot'
            CONSTRAINT couriers_transport_type_check
                CHECK (transport_type IN ('foot', 'bike', 'scooter', 'car')),
        ADD COLUMN is_active boolean NOT NULL DEFAULT true,
        ADD COLUMN created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
    """)
    op.execute("""
        CREATE UNIQUE INDEX couriers_phone_unique
        ON couriers (phone)
        WHERE phone IS NOT NULL
    """)

    op.execute("""
        ALTER TABLE zones
        ADD COLUMN code text
            CONSTRAINT zones_code_format
                CHECK (code IS NULL OR code ~ '^[A-Z0-9_-]{2,32}$'),
        ADD COLUMN description text
            CONSTRAINT zones_description_nonblank
                CHECK (description IS NULL OR description ~ '[^[:space:]]'),
        ADD COLUMN is_active boolean NOT NULL DEFAULT true,
        ADD COLUMN created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
    """)
    op.execute("""
        CREATE UNIQUE INDEX zones_code_unique
        ON zones (code)
        WHERE code IS NOT NULL
    """)

    op.execute("""
        CREATE INDEX shifts_zone_closed
        ON shifts (zone_id, closed_at)
    """)

    op.execute("""
        ALTER TABLE orders
        ADD COLUMN weight_kg numeric(6, 2)
            CONSTRAINT orders_weight_kg_range
                CHECK (
                    weight_kg IS NULL OR (weight_kg > 0 AND weight_kg <= 200)
                ),
        ADD COLUMN priority text NOT NULL DEFAULT 'normal'
            CONSTRAINT orders_priority_check
                CHECK (priority IN ('normal', 'urgent')),
        ADD COLUMN delivery_fee numeric(10, 2)
            CONSTRAINT orders_delivery_fee_nonnegative
                CHECK (delivery_fee IS NULL OR delivery_fee >= 0),
        ADD COLUMN recipient_name text
            CONSTRAINT orders_recipient_name_nonblank
                CHECK (
                    recipient_name IS NULL OR recipient_name ~ '[^[:space:]]'
                ),
        ADD COLUMN recipient_phone text
            CONSTRAINT orders_recipient_phone_nonblank
                CHECK (
                    recipient_phone IS NULL OR recipient_phone ~ '[^[:space:]]'
                ),
        ADD COLUMN comment text
            CONSTRAINT orders_comment_nonblank
                CHECK (comment IS NULL OR comment ~ '[^[:space:]]'),
        ADD COLUMN updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
    """)
    op.execute("""
        UPDATE orders
        SET updated_at = created_at
        WHERE updated_at < created_at
    """)
    op.execute("""
        ALTER TABLE orders
        ADD CONSTRAINT orders_updated_after_created
            CHECK (updated_at >= created_at)
    """)
    op.execute("""
        CREATE INDEX orders_status_zone_created
        ON orders (status, zone_id, created_at DESC)
    """)
    op.execute("""
        CREATE INDEX orders_courier_status
        ON orders (courier_id, status)
    """)
    op.execute("""
        CREATE INDEX orders_priority_status_zone
        ON orders (priority, status, zone_id)
    """)

    op.execute("""
        CREATE TABLE order_status_history (
            id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            order_id integer NOT NULL REFERENCES orders,
            previous_status text
                CHECK (
                    previous_status IS NULL OR previous_status IN (
                        'created',
                        'assigned',
                        'in_transit',
                        'delivered',
                        'cancelled'
                    )
                ),
            new_status text NOT NULL
                CHECK (
                    new_status IN (
                        'created',
                        'assigned',
                        'in_transit',
                        'delivered',
                        'cancelled'
                    )
                ),
            courier_id integer REFERENCES couriers,
            actor_type text NOT NULL
                CHECK (
                    actor_type IN ('client', 'courier', 'system', 'operator')
                ),
            reason text CHECK (reason IS NULL OR reason ~ '[^[:space:]]'),
            changed_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK (previous_status IS DISTINCT FROM new_status)
        )
    """)
    op.execute("""
        CREATE INDEX order_status_history_order_changed
        ON order_status_history (order_id, changed_at, id)
    """)


def downgrade():
    op.execute("DROP INDEX order_status_history_order_changed")
    op.execute("DROP TABLE order_status_history")

    op.execute("DROP INDEX orders_priority_status_zone")
    op.execute("DROP INDEX orders_courier_status")
    op.execute("DROP INDEX orders_status_zone_created")
    op.execute("""
        ALTER TABLE orders
        DROP CONSTRAINT orders_updated_after_created,
        DROP COLUMN updated_at,
        DROP COLUMN comment,
        DROP COLUMN recipient_phone,
        DROP COLUMN recipient_name,
        DROP COLUMN delivery_fee,
        DROP COLUMN priority,
        DROP COLUMN weight_kg
    """)

    op.execute("DROP INDEX shifts_zone_closed")

    op.execute("DROP INDEX zones_code_unique")
    op.execute("""
        ALTER TABLE zones
        DROP COLUMN created_at,
        DROP COLUMN is_active,
        DROP COLUMN description,
        DROP COLUMN code
    """)

    op.execute("DROP INDEX couriers_phone_unique")
    op.execute("""
        ALTER TABLE couriers
        DROP COLUMN created_at,
        DROP COLUMN is_active,
        DROP COLUMN transport_type,
        DROP COLUMN phone
    """)

    op.execute("DROP INDEX clients_phone_unique")
    op.execute("""
        ALTER TABLE clients
        DROP COLUMN created_at,
        DROP COLUMN email,
        DROP COLUMN phone
    """)
