"""Deterministic order lifecycle simulator.

The worker is deliberately separate from request handling.  Each poll claims
due orders with PostgreSQL row locks and appends exactly one sequenced event.
"""

from __future__ import annotations

import argparse
import logging
import math
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from backend.config import get_settings
from backend.db import build_engine
from backend.models import Order, StatusEvent

TRANSITIONS = {
    "PLACED": "ACCEPTED",
    "ACCEPTED": "PREPARING",
    "PREPARING": "OUT_FOR_DELIVERY",
    "OUT_FOR_DELIVERY": "DELIVERED",
}
LOGGER = logging.getLogger("twiggy.worker")


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _next_deadline(db: Session, order: Order, next_state: str, now: datetime) -> datetime | None:
    prep = max(0, order.prep_minutes_snapshot)
    travel = max(0, order.travel_minutes_snapshot)
    if next_state == "ACCEPTED":
        return order.placed_at + timedelta(minutes=max(1, min(30, math.ceil(prep / 3))))
    if next_state == "PREPARING":
        return order.placed_at + timedelta(minutes=max(1, min(60, math.ceil(prep * 2 / 3))))
    if next_state == "OUT_FOR_DELIVERY":
        return order.placed_at + timedelta(minutes=prep)
    if next_state == "DELIVERED":
        return order.placed_at + timedelta(minutes=prep + travel)
    return None


def process_due_orders(db: Session, *, now: datetime | None = None, limit: int = 100) -> int:
    clock = now or datetime.now(UTC)
    changed = 0
    with db.begin():
        orders = db.scalars(
            select(Order)
            .where(
                Order.next_transition_at.is_not(None), Order.next_transition_at <= clock, Order.state.in_(TRANSITIONS)
            )
            .order_by(Order.next_transition_at, Order.id)
            .limit(max(1, min(limit, 500)))
            .with_for_update(skip_locked=True)
        ).all()
        for order in orders:
            while (
                order.state in TRANSITIONS
                and order.next_transition_at is not None
                and _utc(order.next_transition_at) <= clock
            ):
                next_state = TRANSITIONS[order.state]
                transition_at = order.next_transition_at
                order.state = next_state
                order.state_version += 1
                # The order has entered ``next_state``; schedule the deadline
                # for its upcoming destination. Deadlines are absolute from
                # the immutable placement snapshots, so overdue catch-up can
                # append each historical event at its stored deadline.
                destination_state = TRANSITIONS.get(next_state)
                order.next_transition_at = (
                    None if destination_state is None else _next_deadline(db, order, destination_state, clock)
                )
                # autoflush is disabled; state_version is the in-transaction
                # monotonic sequence and avoids duplicate seq values during
                # overdue catch-up.
                db.add(
                    StatusEvent(
                        order_id=order.id,
                        seq=order.state_version,
                        status=next_state,
                        occurred_at=transition_at,
                    )
                )
                changed += 1
    return changed


def run_forever(factory: sessionmaker, poll_seconds: float = 1.0) -> None:
    while True:
        try:
            with factory() as db:
                process_due_orders(db)
        except SQLAlchemyError:
            LOGGER.exception("order_lifecycle_poll_failed")
        time.sleep(max(0.05, poll_seconds))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--poll-seconds", type=float, default=1.0)
    args = parser.parse_args()
    settings = get_settings()
    engine = build_engine(
        settings.model_copy(update={"database_url": settings.worker_database_url or settings.database_url})
    )
    try:
        run_forever(
            sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session), args.poll_seconds
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
