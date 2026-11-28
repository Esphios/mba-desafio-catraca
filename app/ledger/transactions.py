from collections.abc import Callable
from datetime import datetime
from time import sleep

from django.db import DatabaseError, connection, transaction

_TRANSACTION_ATTEMPTS = 3
_ABORTED_STATES = {'40001', '40P01'}


class LedgerStorageError(Exception):
    """An operational failure. Its public message contains no database row details."""


def database_now() -> datetime:
    with connection.cursor() as cursor:
        cursor.execute('SELECT clock_timestamp()')
        return cursor.fetchone()[0]


def run_transaction[T](operation: Callable[[], T]) -> T:
    """Return only after commit. Replay only PostgreSQL-confirmed whole-transaction aborts."""
    if not transaction.get_autocommit():
        raise RuntimeError('The ledger must own the outer transaction.')

    committed = False

    def mark_committed():
        nonlocal committed
        committed = True

    for attempt in range(1, _TRANSACTION_ATTEMPTS + 1):
        try:
            with transaction.atomic(durable=True):
                # This must run before callbacks registered by consumers or signals.
                transaction.on_commit(mark_committed)
                result = operation()
            return result
        except DatabaseError as exc:
            state = getattr(exc.__cause__, 'sqlstate', None)
            if committed or state not in _ABORTED_STATES or attempt == _TRANSACTION_ATTEMPTS:
                break
        sleep(0.01 * attempt)

    raise LedgerStorageError('Ledger transaction failed.')
