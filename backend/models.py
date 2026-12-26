"""SQLAlchemy 2.0 models for the foundation schema.

The application tables live in the private ``twiggy`` schema.  The model layer
contains no HTTP or LLM concerns and is shared by REST, MCP and worker code.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    Numeric,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

SCHEMA = "twiggy"
metadata = MetaData(schema=SCHEMA)


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    metadata = metadata


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("kind in ('member', 'eval')", name="ck_users_kind"),
        CheckConstraint(
            "(kind = 'member' and email_normalized is not null and password_hash is not null) "
            "or (kind = 'eval' and email_normalized is null and password_hash is null)",
            name="ck_users_credentials_by_kind",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="member")
    email_normalized: Mapped[str | None] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Profile(Base):
    __tablename__ = "profiles"
    __table_args__ = (
        CheckConstraint("diet in ('veg', 'jain', 'eggetarian', 'nonveg')", name="ck_profiles_diet"),
        CheckConstraint("default_budget is null or default_budget >= 0", name="ck_profiles_budget"),
        CheckConstraint("version >= 1", name="ck_profiles_version"),
        ForeignKeyConstraint(
            ["user_id", "active_address_id"],
            [f"{SCHEMA}.addresses.user_id", f"{SCHEMA}.addresses.id"],
            name="fk_profiles_active_address_owner",
            use_alter=True,
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"), primary_key=True
    )
    diet: Mapped[str] = mapped_column(String(16), nullable=False)
    city: Mapped[str] = mapped_column(String(64), nullable=False)
    default_budget: Mapped[int | None] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    active_address_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))


class Allergen(Base):
    __tablename__ = "allergens"
    slug: Mapped[str] = mapped_column(String(64), primary_key=True)


class ProfileAllergen(Base):
    __tablename__ = "profile_allergens"
    __table_args__ = (PrimaryKeyConstraint("user_id", "slug"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"), nullable=False
    )
    slug: Mapped[str] = mapped_column(String(64), ForeignKey(f"{SCHEMA}.allergens.slug"), nullable=False)


class Address(Base):
    __tablename__ = "addresses"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_addresses_owner_id"),
        CheckConstraint("lat between -90 and 90", name="ck_addresses_lat"),
        CheckConstraint("lng between -180 and 180", name="ck_addresses_lng"),
        CheckConstraint("source in ('user', 'eval_fixture')", name="ck_addresses_source"),
        CheckConstraint("version >= 1", name="ck_addresses_version"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"), nullable=False
    )
    label: Mapped[str] = mapped_column(String(80), nullable=False)
    address_text: Mapped[str] = mapped_column(Text, nullable=False)
    city: Mapped[str] = mapped_column(String(64), nullable=False)
    recipient_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    mobile_number: Mapped[str | None] = mapped_column(String(15), nullable=True)
    house_flat_number: Mapped[str | None] = mapped_column(String(80), nullable=True)
    building_society_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    street_locality: Mapped[str | None] = mapped_column(String(200), nullable=True)
    landmark: Mapped[str | None] = mapped_column(String(160), nullable=True)
    state: Mapped[str | None] = mapped_column(String(80), nullable=True)
    postal_code: Mapped[str | None] = mapped_column(String(6), nullable=True)
    lat: Mapped[float] = mapped_column(Numeric(9, 6), nullable=False)
    lng: Mapped[float] = mapped_column(Numeric(9, 6), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="user")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))


class Restaurant(Base):
    __tablename__ = "restaurants"
    __table_args__ = (
        CheckConstraint("rating between 0 and 5", name="ck_restaurants_rating"),
        CheckConstraint("price_band between 1 and 4", name="ck_restaurants_price_band"),
        Index("ix_restaurants_city_open_cuisine_rating", "city", "is_open", "cuisine", "rating"),
    )

    id: Mapped[str] = mapped_column(String(4), primary_key=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    city: Mapped[str] = mapped_column(String(64), nullable=False)
    cuisine: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    lat: Mapped[float] = mapped_column(Numeric(9, 6), nullable=False)
    lng: Mapped[float] = mapped_column(Numeric(9, 6), nullable=False)
    rating: Mapped[float] = mapped_column(Numeric(2, 1), nullable=False)
    open_hours: Mapped[str] = mapped_column(String(32), nullable=False)
    is_open: Mapped[bool] = mapped_column(Boolean, nullable=False)
    price_band: Mapped[int] = mapped_column(Integer, nullable=False)


class Dish(Base):
    __tablename__ = "dishes"
    __table_args__ = (
        CheckConstraint("veg_type in ('veg', 'egg', 'nonveg')", name="ck_dishes_veg_type"),
        CheckConstraint("spice_level between 0 and 5", name="ck_dishes_spice"),
        CheckConstraint("price > 0", name="ck_dishes_price"),
        CheckConstraint("prep_minutes > 0", name="ck_dishes_prep"),
        CheckConstraint("rating between 0 and 5", name="ck_dishes_rating"),
        ForeignKeyConstraint(["restaurant_id"], [f"{SCHEMA}.restaurants.id"], ondelete="RESTRICT"),
        UniqueConstraint("restaurant_id", "id", name="uq_dishes_restaurant_id"),
        Index("ix_dishes_restaurant_diet_price", "restaurant_id", "veg_type", "price"),
    )

    id: Mapped[str] = mapped_column(String(5), primary_key=True)
    restaurant_id: Mapped[str] = mapped_column(String(4), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    veg_type: Mapped[str] = mapped_column(String(16), nullable=False)
    jain_friendly: Mapped[bool] = mapped_column(Boolean, nullable=False)
    spice_level: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[int] = mapped_column(Integer, nullable=False)
    prep_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    rating: Mapped[float] = mapped_column(Numeric(2, 1), nullable=False)


class DishAllergen(Base):
    __tablename__ = "dish_allergens"
    __table_args__ = (
        PrimaryKeyConstraint("dish_id", "slug"),
        ForeignKeyConstraint(["dish_id"], [f"{SCHEMA}.dishes.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["slug"], [f"{SCHEMA}.allergens.slug"], ondelete="RESTRICT"),
        Index("ix_dish_allergens_slug_dish", "slug", "dish_id"),
    )

    dish_id: Mapped[str] = mapped_column(String(5), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)


class Cart(Base):
    __tablename__ = "carts"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_carts_owner_id"),
        UniqueConstraint("id", "restaurant_id", name="uq_carts_id_restaurant"),
        ForeignKeyConstraint(
            ["user_id", "address_id"],
            [f"{SCHEMA}.addresses.user_id", f"{SCHEMA}.addresses.id"],
            name="fk_carts_address_owner",
        ),
        CheckConstraint("version >= 1", name="ck_carts_version"),
        CheckConstraint("default_override_limit is null or default_override_limit >= 0", name="ck_carts_override"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    restaurant_id: Mapped[str | None] = mapped_column(String(4), ForeignKey(f"{SCHEMA}.restaurants.id"))
    address_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    active_constraints: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    default_override_limit: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class CartItem(Base):
    __tablename__ = "cart_items"
    __table_args__ = (
        PrimaryKeyConstraint("cart_id", "dish_id"),
        ForeignKeyConstraint(["cart_id"], [f"{SCHEMA}.carts.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["dish_id"], [f"{SCHEMA}.dishes.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["cart_id", "restaurant_id"],
            [f"{SCHEMA}.carts.id", f"{SCHEMA}.carts.restaurant_id"],
            name="fk_cart_items_cart_restaurant",
        ),
        ForeignKeyConstraint(
            ["restaurant_id", "dish_id"],
            [f"{SCHEMA}.dishes.restaurant_id", f"{SCHEMA}.dishes.id"],
            name="fk_cart_items_dish_restaurant",
        ),
        CheckConstraint("quantity between 1 and 99", name="ck_cart_items_quantity"),
    )

    cart_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    restaurant_id: Mapped[str] = mapped_column(String(4), nullable=False)
    dish_id: Mapped[str] = mapped_column(String(5), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    __table_args__ = (
        UniqueConstraint("jti_digest", name="uq_auth_sessions_jti_digest"),
        UniqueConstraint("id", "user_id", name="uq_auth_sessions_owner_id"),
        CheckConstraint("channel in ('member', 'external', 'eval', 'genie')", name="ck_auth_sessions_channel"),
        CheckConstraint("length(scopes) > 0", name="ck_auth_sessions_scopes"),
        CheckConstraint("expires_at > created_at", name="ck_auth_sessions_expiry"),
        ForeignKeyConstraint(
            ["parent_session_id", "user_id"],
            [f"{SCHEMA}.auth_sessions.id", f"{SCHEMA}.auth_sessions.user_id"],
            name="fk_auth_sessions_parent_owner",
        ),
        Index("ix_auth_sessions_user_active", "user_id", "revoked_at", "expires_at"),
        Index("ix_auth_sessions_parent", "parent_session_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"), nullable=False
    )
    parent_session_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    execution_thread_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    execution_generation: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    jti_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    audience: Mapped[str] = mapped_column(String(128), nullable=False)
    scopes: Mapped[str] = mapped_column(String(512), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Confirmation(Base):
    __tablename__ = "confirmations"
    __table_args__ = (
        UniqueConstraint("user_id", "id_digest", name="uq_confirmations_owner_digest"),
        ForeignKeyConstraint(["cart_id", "user_id"], [f"{SCHEMA}.carts.id", f"{SCHEMA}.carts.user_id"]),
        CheckConstraint("expires_at > created_at", name="ck_confirmations_expiry"),
        ForeignKeyConstraint(
            ["user_id", "address_id"],
            [f"{SCHEMA}.addresses.user_id", f"{SCHEMA}.addresses.id"],
            name="fk_confirmations_address_owner",
        ),
        Index("ix_confirmations_cart_version", "cart_id", "cart_version"),
    )

    id_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    cart_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    cart_version: Mapped[int] = mapped_column(Integer, nullable=False)
    profile_version: Mapped[int] = mapped_column(Integer, nullable=False)
    address_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    address_version: Mapped[int] = mapped_column(Integer, nullable=False)
    summary: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    handle_ciphertext: Mapped[str | None] = mapped_column(String(1024))
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    session_binding: Mapped[str | None] = mapped_column(String(64))
    high_ack_digest: Mapped[str | None] = mapped_column(String(64))
    high_ack_ciphertext: Mapped[str | None] = mapped_column(String(1024))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("user_id", "confirmation_digest", name="uq_orders_confirmation"),
        UniqueConstraint("id", "user_id", name="uq_orders_owner_id"),
        ForeignKeyConstraint(
            ["user_id", "confirmation_digest"],
            [f"{SCHEMA}.confirmations.user_id", f"{SCHEMA}.confirmations.id_digest"],
            name="fk_orders_confirmation_owner",
        ),
        ForeignKeyConstraint(["restaurant_id"], [f"{SCHEMA}.restaurants.id"], ondelete="RESTRICT"),
        CheckConstraint(
            "state in ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')",
            name="ck_orders_state",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"), nullable=False
    )
    confirmation_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    restaurant_id: Mapped[str] = mapped_column(String(4), nullable=False)
    address_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    total: Mapped[int] = mapped_column(Integer, nullable=False)
    eta_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    prep_minutes_snapshot: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    travel_minutes_snapshot: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="PLACED")
    state_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    next_transition_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    placed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        PrimaryKeyConstraint("order_id", "dish_id"),
        ForeignKeyConstraint(["order_id"], [f"{SCHEMA}.orders.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["dish_id"], [f"{SCHEMA}.dishes.id"], ondelete="RESTRICT"),
        CheckConstraint("quantity > 0", name="ck_order_items_quantity"),
        CheckConstraint("unit_price >= 0", name="ck_order_items_unit_price"),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    dish_id: Mapped[str] = mapped_column(String(5), nullable=False)
    snapshot_name: Mapped[str] = mapped_column(String(160), nullable=False)
    veg_type: Mapped[str] = mapped_column(String(16), nullable=False)
    jain_friendly: Mapped[bool] = mapped_column(Boolean, nullable=False)
    allergens: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    spice_level: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[int] = mapped_column(Integer, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)


class StatusEvent(Base):
    __tablename__ = "status_events"
    __table_args__ = (
        PrimaryKeyConstraint("order_id", "seq"),
        CheckConstraint(
            "status in ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')",
            name="ck_status_events_status",
        ),
        CheckConstraint("seq >= 1", name="ck_status_events_seq"),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.orders.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class PreferenceMemory(Base):
    __tablename__ = "preference_memory"
    __table_args__ = (
        PrimaryKeyConstraint("user_id", "dish_id"),
        ForeignKeyConstraint(
            ["source_order_id", "user_id"],
            [f"{SCHEMA}.orders.id", f"{SCHEMA}.orders.user_id"],
            name="fk_preference_memory_order_owner",
        ),
        CheckConstraint("delivered_quantity > 0", name="ck_preference_memory_quantity"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"), nullable=False
    )
    dish_id: Mapped[str] = mapped_column(
        String(5), ForeignKey(f"{SCHEMA}.dishes.id", ondelete="RESTRICT"), nullable=False
    )
    last_delivered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    delivered_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    source_order_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (CheckConstraint("version >= 1", name="ck_conversations_version"),)
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"), nullable=False
    )
    graph_checkpoint: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class GenieApproval(Base):
    """Browser approval for a preview created by a delegated Genie session.

    This is deliberately separate from ``ApprovalAction``: the latter is the
    member checkout flow, while this table records the independent browser
    gesture that authorizes a server-side delegated MCP placement.
    """

    __tablename__ = "genie_approvals"
    __table_args__ = (
        UniqueConstraint("confirmation_digest", "stage", name="uq_genie_approvals_confirmation_stage"),
        ForeignKeyConstraint(
            ["confirmation_digest", "user_id"],
            [f"{SCHEMA}.confirmations.id_digest", f"{SCHEMA}.confirmations.user_id"],
            name="fk_genie_approvals_confirmation_owner",
        ),
        CheckConstraint("stage in ('normal', 'high')", name="ck_genie_approvals_stage"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"), nullable=False
    )
    confirmation_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    cart_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    cart_version: Mapped[int] = mapped_column(Integer, nullable=False)
    profile_version: Mapped[int] = mapped_column(Integer, nullable=False)
    address_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    address_version: Mapped[int] = mapped_column(Integer, nullable=False)
    stage: Mapped[str] = mapped_column(String(16), nullable=False)
    browser_session_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Turn(Base):
    __tablename__ = "turns"
    __table_args__ = (
        UniqueConstraint("conversation_id", "sequence", name="uq_turns_sequence"),
        UniqueConstraint("conversation_id", "request_id", name="uq_turns_request_id"),
        CheckConstraint("sequence >= 1", name="ck_turns_sequence"),
        CheckConstraint(
            "execution_status in ('in_progress', 'completed', 'failed', 'interrupted')",
            name="ck_turns_execution_status",
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.conversations.id", ondelete="CASCADE"), nullable=False
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(24), nullable=False)
    sanitized_context: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(128))
    request_digest: Mapped[str | None] = mapped_column(String(64))
    execution_generation: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    execution_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="completed", server_default="completed"
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class MutationReceipt(Base):
    __tablename__ = "mutation_receipts"
    __table_args__ = (PrimaryKeyConstraint("user_id", "operation", "request_id"),)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"), nullable=False
    )
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    request_id: Mapped[str] = mapped_column(String(128), nullable=False)
    input_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    result_reference: Mapped[str] = mapped_column(String(128), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ActionChallenge(Base):
    __tablename__ = "action_challenges"
    __table_args__ = (
        ForeignKeyConstraint(
            ["cart_id", "user_id"],
            [f"{SCHEMA}.carts.id", f"{SCHEMA}.carts.user_id"],
            name="fk_action_challenges_cart_owner",
        ),
        CheckConstraint("cart_version >= 1", name="ck_action_challenges_cart_version"),
    )
    nonce_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"), nullable=False
    )
    cart_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    cart_version: Mapped[int] = mapped_column(Integer, nullable=False)
    confirmation_digest: Mapped[str | None] = mapped_column(String(64))
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)
    channel: Mapped[str] = mapped_column(String(16), nullable=False, default="member", server_default="member")
    session_binding: Mapped[str | None] = mapped_column(String(64))
    proposal: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    proposed_limit: Mapped[int | None] = mapped_column(Integer)
    normalized_patch: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ApprovalAction(Base):
    __tablename__ = "approval_actions"
    __table_args__ = (
        UniqueConstraint("action_nonce_digest", name="uq_approval_actions_nonce"),
        UniqueConstraint("confirmation_digest", "kind", name="uq_approval_actions_confirmation_kind"),
        ForeignKeyConstraint(
            ["confirmation_digest", "user_id"],
            [f"{SCHEMA}.confirmations.id_digest", f"{SCHEMA}.confirmations.user_id"],
            name="fk_approval_actions_confirmation_owner",
        ),
        ForeignKeyConstraint(["cart_id", "user_id"], [f"{SCHEMA}.carts.id", f"{SCHEMA}.carts.user_id"]),
        CheckConstraint(
            "kind in ('normal', 'high', 'default_override', 'constraint_revision')",
            name="ck_approval_actions_kind",
        ),
        CheckConstraint("source in ('web_action', 'external_assertion')", name="ck_approval_actions_source"),
        CheckConstraint("cart_version >= 1", name="ck_approval_actions_cart_version"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"), nullable=False
    )
    confirmation_digest: Mapped[str | None] = mapped_column(String(64))
    cart_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    cart_version: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    approved_limit: Mapped[int | None] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(24), nullable=False)
    action_nonce_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class RateLimitBucket(Base):
    __tablename__ = "rate_limit_buckets"
    __table_args__ = (Index("ix_rate_limit_buckets_updated", "updated_at"),)

    bucket_key: Mapped[str] = mapped_column(String(320), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
