"""Read-only persisted-state evidence for isolated evaluation databases."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from backend.models import Cart, CartItem, Confirmation, Conversation, MutationReceipt, Order, StatusEvent, Turn, User


def inspect_subject(database_url: str | None, subject: str | None) -> dict[str, Any]:
    if not database_url or not subject:
        return {"available": False, "reason": "EVAL_DATABASE_URL or subject unavailable"}
    try:
        user_id = uuid.UUID(subject)
    except ValueError:
        return {"available": False, "reason": "subject is not a UUID"}
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            with connection.begin():
                connection.execute(text("SET TRANSACTION READ ONLY"))
                session = Session(bind=connection, expire_on_commit=False)
                try:
                    user = session.get(User, user_id)
                    cart = session.scalar(select(Cart).where(Cart.user_id == user_id))
                    cart_item_count = (
                        session.scalar(select(func.count()).select_from(CartItem).where(CartItem.cart_id == cart.id))
                        if cart
                        else 0
                    )
                    order_count = (
                        session.scalar(select(func.count()).select_from(Order).where(Order.user_id == user_id)) or 0
                    )
                    event_count = (
                        session.scalar(
                            select(func.count())
                            .select_from(StatusEvent)
                            .join(Order, StatusEvent.order_id == Order.id)
                            .where(Order.user_id == user_id)
                        )
                        or 0
                    )
                    return {
                        "available": True,
                        "user_kind": user.kind if user else None,
                        "cart_id": str(cart.id) if cart else None,
                        "cart_version": cart.version if cart else None,
                        "cart_item_count": int(cart_item_count or 0),
                        "order_count": int(order_count),
                        "status_event_count": int(event_count),
                        "confirmation_count": int(
                            session.scalar(
                                select(func.count()).select_from(Confirmation).where(Confirmation.user_id == user_id)
                            )
                            or 0
                        ),
                        "receipt_count": int(
                            session.scalar(
                                select(func.count())
                                .select_from(MutationReceipt)
                                .where(MutationReceipt.user_id == user_id)
                            )
                            or 0
                        ),
                        "conversation_count": int(
                            session.scalar(
                                select(func.count()).select_from(Conversation).where(Conversation.user_id == user_id)
                            )
                            or 0
                        ),
                        "turn_count": int(
                            session.scalar(
                                select(func.count())
                                .select_from(Turn)
                                .join(Conversation, Turn.conversation_id == Conversation.id)
                                .where(Conversation.user_id == user_id)
                            )
                            or 0
                        ),
                    }
                finally:
                    session.close()
    except Exception as exc:  # noqa: BLE001 - evidence records unavailable inspection
        return {"available": False, "reason": type(exc).__name__}
    finally:
        engine.dispose()
