from django.db import connection

from core.models import Counter


def next_number(name: str) -> int:
    """Next value of a gapless sequence.

    Must run inside the caller's transaction.atomic() that also saves the numbered row, so a rollback
    gives the number back. The row lock serialises concurrent callers.
    """
    if not connection.in_atomic_block:
        raise RuntimeError("next_number() must be called inside transaction.atomic()")
    Counter.objects.get_or_create(name=name)
    counter = Counter.objects.select_for_update().get(name=name)
    counter.value += 1
    counter.save(update_fields=["value"])
    return counter.value
