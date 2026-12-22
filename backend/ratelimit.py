"""Small process-local limiter used until the production quota store is selected."""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session


class SlidingWindowLimiter:
    def __init__(self, limit: int, window_seconds: int = 60) -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            events = self._events[key]
            while events and events[0] <= cutoff:
                events.popleft()
            if len(events) >= self.limit:
                return False
            events.append(now)
            return True


def database_allow(db: Session, *, key: str, limit: int, window_seconds: int = 60) -> bool:
    """Atomically consume a PostgreSQL-backed quota and commit its accounting."""
    now = datetime.now(UTC)
    epoch = int(now.timestamp()) // window_seconds * window_seconds
    window = datetime.fromtimestamp(epoch, UTC)
    try:
        result = db.execute(
            text(
                """
                INSERT INTO twiggy.rate_limit_buckets
                    (bucket_key, window_start, count, updated_at)
                VALUES (:key, :window_start, 1, :updated_at)
                ON CONFLICT (bucket_key) DO UPDATE
                SET count = CASE
                        WHEN twiggy.rate_limit_buckets.window_start < :window_start
                        THEN 1 ELSE twiggy.rate_limit_buckets.count + 1 END,
                    window_start = CASE
                        WHEN twiggy.rate_limit_buckets.window_start < :window_start
                        THEN :window_start ELSE twiggy.rate_limit_buckets.window_start END,
                    updated_at = :updated_at
                RETURNING count
                """
            ),
            {"key": key, "window_start": window, "updated_at": now},
        )
        count = int(result.scalar_one())
        db.execute(
            text("DELETE FROM twiggy.rate_limit_buckets WHERE updated_at < :cutoff"),
            {"cutoff": now - timedelta(minutes=10)},
        )
        db.commit()
        return count <= limit
    except SQLAlchemyError:
        db.rollback()
        return False
