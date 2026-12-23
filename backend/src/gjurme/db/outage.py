"""Is a database error an outage, and how soon is it worth asking again (ADR-039)?"""

from __future__ import annotations

from sqlalchemy.exc import OperationalError

# A connection that dropped or was refused may work again in a moment.
RETRY_SOON = 5
# A free plan's used-up month (Neon: "Your account or project has exceeded the quota") does not
# end in a moment: ask again after a pipeline interval.
RETRY_LATER = 1800


def outage_retry_after(exc: OperationalError) -> int | None:
    """Seconds until a client should ask again, or None when the database did answer: a query
    that ran too long is an ``OperationalError`` too, and says nothing about an outage."""
    if exc.statement is not None and not exc.connection_invalidated:
        return None
    reason = str(exc.orig).lower()
    return RETRY_LATER if "exceeded" in reason and "quota" in reason else RETRY_SOON
