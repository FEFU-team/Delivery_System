import os
from datetime import datetime

import psycopg2

LOCK_TIMEOUT = "2s"
STATEMENT_TIMEOUT = "5s"


def connect():
    return psycopg2.connect(os.environ["DATABASE_URL"])


def set_local_timeouts(cursor) -> None:
    cursor.execute("SET LOCAL lock_timeout = %s", (LOCK_TIMEOUT,))
    cursor.execute("SET LOCAL statement_timeout = %s", (STATEMENT_TIMEOUT,))


def get_clock_timestamp(cursor) -> datetime:
    cursor.execute("SELECT clock_timestamp()")
    return cursor.fetchone()[0]
