from alembic import op

revision = "0003_courier_matching"
down_revision = "0002_outbox"


def upgrade():
    op.execute("""
        ALTER TABLE shifts
        ADD COLUMN last_released_at timestamptz
            CONSTRAINT shifts_last_released_after_open
                CHECK (last_released_at >= opened_at),
        ADD CONSTRAINT shifts_last_released_before_close
            CHECK (last_released_at <= closed_at)
    """)
    op.execute("""
        DO $$
        DECLARE
            duplicates text;
        BEGIN
            SELECT string_agg(
                format('courier_id=%s (count=%s)', courier_id, cnt),
                ', ' ORDER BY courier_id
            )
            INTO duplicates
            FROM (
                SELECT courier_id, count(*) AS cnt
                FROM orders
                WHERE status IN ('assigned', 'in_transit')
                GROUP BY courier_id
                HAVING count(*) > 1
            ) AS dup;

            IF duplicates IS NOT NULL THEN
                RAISE EXCEPTION
                    'Cannot create one_active_order_per_courier: %',
                    duplicates;
            END IF;
        END $$;
    """)
    op.execute("""
        CREATE UNIQUE INDEX one_active_order_per_courier
        ON orders (courier_id)
        WHERE status IN ('assigned', 'in_transit')
    """)
    op.execute("""
        CREATE INDEX orders_waiting_queue
        ON orders (zone_id, created_at, id)
        WHERE status = 'created'
    """)


def downgrade():
    op.execute("DROP INDEX orders_waiting_queue")
    op.execute("DROP INDEX one_active_order_per_courier")
    op.execute("""
        ALTER TABLE shifts
        DROP CONSTRAINT shifts_last_released_before_close,
        DROP COLUMN last_released_at
    """)
