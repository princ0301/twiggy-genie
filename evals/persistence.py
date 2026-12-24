"""Read-only persisted-state evidence for isolated evaluation databases."""

from __future__ import annotations

import uuid
from typing import Any, cast
from urllib.parse import urlsplit

from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from backend.models import (
    Address,
    Cart,
    CartItem,
    Confirmation,
    Conversation,
    Dish,
    MutationReceipt,
    Order,
    OrderItem,
    StatusEvent,
    Turn,
    User,
)


def validate_evaluation_database_url(database_url: str, *, allow_remote: bool = False) -> None:
    parsed = urlsplit(database_url.replace("+psycopg", ""))
    host = (parsed.hostname or "").lower()
    name = (parsed.path or "").lower()
    if "supabase" in host or "supabase" in database_url.lower():
        raise ValueError("evaluation database cannot be Supabase")
    if any(marker in name for marker in ("prod", "production")):
        raise ValueError("evaluation database name looks production-like")
    if host not in {"localhost", "127.0.0.1", "::1"} and not allow_remote:
        raise ValueError("remote evaluation database requires explicit approval")


def verify_read_only_database(database_url: str, *, allow_remote: bool = False) -> dict[str, Any]:
    validate_evaluation_database_url(database_url, allow_remote=allow_remote)
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            with connection.begin():
                connection.execute(text("SET TRANSACTION READ ONLY"))
                row = (
                    connection.execute(
                        text(
                            "SELECT current_database() AS database_name, current_schema() AS "
                            "schema_name, current_user AS role"
                        )
                    )
                    .mappings()
                    .one()
                )
                return {"available": True, **dict(row)}
    finally:
        engine.dispose()


def inspect_subject(database_url: str | None, subject: str | None) -> dict[str, Any]:
    if not database_url or not subject:
        return {"available": False, "reason": "EVAL_DATABASE_URL or subject unavailable"}
    try:
        validate_evaluation_database_url(database_url)
    except ValueError as exc:
        return {"available": False, "reason": str(exc)}
    try:
        user_id = uuid.UUID(subject)
    except ValueError:
        return {"available": False, "reason": "subject is not a UUID"}
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            with connection.begin():
                connection.execute(text("SET TRANSACTION READ ONLY"))
                database_name = connection.execute(text("SELECT current_database()")).scalar_one()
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
                    cart_snapshot: dict[str, Any] = {
                        "id": str(cart.id) if cart else None,
                        "version": cart.version if cart else None,
                        "restaurant_id": cart.restaurant_id if cart else None,
                        "address_id": str(cart.address_id) if cart and cart.address_id else None,
                        "total": 0,
                        "address": None,
                        "items": [
                            {
                                "dish_id": item.dish_id,
                                "restaurant_id": item.restaurant_id,
                                "quantity": item.quantity,
                                "unit_price": int(
                                    session.scalar(select(Dish.price).where(Dish.id == item.dish_id)) or 0
                                ),
                            }
                            for item in session.scalars(select(CartItem).where(CartItem.cart_id == cart.id)).all()
                        ]
                        if cart
                        else [],
                    }
                    cart_items_snapshot = cast(list[dict[str, Any]], cart_snapshot["items"])
                    cart_snapshot["total"] = sum(
                        int(item.get("unit_price", 0)) * int(item.get("quantity", 0)) for item in cart_items_snapshot
                    )
                    if cart and cart.address_id:
                        address = session.get(Address, cart.address_id)
                        if address:
                            cart_snapshot["address"] = {
                                "id": str(address.id),
                                "version": address.version,
                                "label": address.label,
                                "address_text": address.address_text,
                                "city": address.city,
                                "lat": float(address.lat),
                                "lng": float(address.lng),
                            }
                    order_rows = session.scalars(
                        select(Order).where(Order.user_id == user_id).order_by(Order.placed_at, Order.id)
                    ).all()
                    order_snapshot = []
                    for order in order_rows:
                        items = session.scalars(select(OrderItem).where(OrderItem.order_id == order.id)).all()
                        events = session.scalars(
                            select(StatusEvent).where(StatusEvent.order_id == order.id).order_by(StatusEvent.seq)
                        ).all()
                        order_snapshot.append(
                            {
                                "id": str(order.id),
                                "total": order.total,
                                "address": order.address_snapshot,
                                "state": order.state,
                                "restaurant_id": order.restaurant_id,
                                "items": [
                                    {"dish_id": item.dish_id, "quantity": item.quantity, "unit_price": item.unit_price}
                                    for item in items
                                ],
                                "events": [
                                    {"seq": event.seq, "status": event.status, "at": event.occurred_at.isoformat()}
                                    for event in events
                                ],
                            }
                        )
                    return {
                        "available": True,
                        "subject": str(user_id),
                        "database_name": database_name,
                        "user_kind": user.kind if user else None,
                        "cart_id": str(cart.id) if cart else None,
                        "cart_version": cart.version if cart else None,
                        "cart_item_count": int(cart_item_count or 0),
                        "cart": cart_snapshot,
                        "orders": order_snapshot,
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
                        "provider_identities": sorted(
                            {
                                str((conversation.graph_checkpoint or {}).get("provider"))
                                for conversation in session.scalars(
                                    select(Conversation).where(Conversation.user_id == user_id)
                                ).all()
                                if (conversation.graph_checkpoint or {}).get("provider")
                            }
                        ),
                        "model_identities": sorted(
                            {
                                str((conversation.graph_checkpoint or {}).get("model"))
                                for conversation in session.scalars(
                                    select(Conversation).where(Conversation.user_id == user_id)
                                ).all()
                                if (conversation.graph_checkpoint or {}).get("model")
                            }
                        ),
                    }
                finally:
                    session.close()
    except Exception as exc:  # noqa: BLE001 - evidence records unavailable inspection
        return {"available": False, "reason": type(exc).__name__}
    finally:
        engine.dispose()
