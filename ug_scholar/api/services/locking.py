from contextlib import contextmanager

from django.db import connection


# All fetch entry points share this lock, including the management command.
# PostgreSQL releases it automatically if a worker process/connection dies.
SYNC_LOCK_ID = 73492718021


@contextmanager
def sync_execution_lock():
    if connection.vendor != "postgresql":
        # Local SQLite retains the conditional run claim in process_sync_run.
        yield True
        return
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [SYNC_LOCK_ID])
        acquired = cursor.fetchone()[0]
    try:
        yield acquired
    finally:
        if acquired and connection.connection is not None:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [SYNC_LOCK_ID])
