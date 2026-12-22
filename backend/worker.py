"""Deterministic order lifecycle simulator.

The worker is deliberately separate from request handling.  Each poll claims
due orders with PostgreSQL row locks and appends exactly one sequenced event.
"""

from __future__ import annotations

import argparse
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.config import get_settings
from backend.db import build_engine
from backend.models import Dish, Order, OrderItem, StatusEvent

TRANSITIONS = {
    "PLACED": "ACCEPTED",
    "ACCEPTED": "PREPARING",
    "PREPARING": "OUT_FOR_DELIVERY",
    "OUT_FOR_DELIVERY": "DELIVERED",
}


def _next_deadline(db: Session, order: Order, next_state: str, now: datetime) -> datetime | None:
    if next_state == "ACCEPTED":
        return order.placed_at + timedelta(minutes=1)
    if next_state == "PREPARING":
        return order.placed_at + timedelta(minutes=2)
    if next_state == "OUT_FOR_DELIVERY":
        dish_ids = db.scalars(select(OrderItem.dish_id).where(OrderItem.order_id == order.id)).all()
        prep = (
            db.scalar(
                select(Dish.prep_minutes).where(Dish.id.in_(dish_ids)).order_by(Dish.prep_minutes.desc()).limit(1)
            )
            or 10
        )
        # The order ETA is authoritative and includes the maximum preparation
        # time plus travel; use a bounded midpoint for the preparation phase.
        return order.placed_at + timedelta(minutes=max(2, min(order.eta_minutes, int(prep))))
    if next_state == "DELIVERED":
        return order.placed_at + timedelta(minutes=order.eta_minutes)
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
                and order.next_transition_at <= clock
            ):
                next_state = TRANSITIONS[order.state]
                transition_at = order.next_transition_at
                order.state = next_state
                order.state_version += 1
                order.next_transition_at = _next_deadline(db, order, next_state, clock)
                seq = (
                    db.scalar(
                        select(StatusEvent.seq)
                        .where(StatusEvent.order_id == order.id)
                        .order_by(StatusEvent.seq.desc())
                        .limit(1)
                    )
                    or 0
                )
                db.add(StatusEvent(order_id=order.id, seq=seq + 1, status=next_state, occurred_at=transition_at))
                changed += 1
    return changed


def run_forever(factory: sessionmaker, poll_seconds: float = 1.0) -> None:
    while True:
        with factory() as db:
            process_due_orders(db)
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
