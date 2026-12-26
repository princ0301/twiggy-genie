"""Foundation use cases shared by REST and future MCP adapters."""

from __future__ import annotations

import statistics
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.auth import Principal, create_session_record, hash_password, verify_password
from backend.config import Settings, get_settings
from backend.models import (
    Address,
    AuthSession,
    Cart,
    Dish,
    PreferenceMemory,
    Profile,
    ProfileAllergen,
    Restaurant,
    User,
)
from backend.schemas import AddressCreate, AddressUpdate, ProfileInput, ProfilePatch


class DomainError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 422, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}


def preference_context(db: Session, user_id: uuid.UUID) -> dict[str, str] | None:
    """Return only the owner-scoped, current-catalogue identity for a usual dish."""
    row = db.execute(
        select(PreferenceMemory, Dish)
        .join(Dish, Dish.id == PreferenceMemory.dish_id)
        .where(PreferenceMemory.user_id == user_id)
        .order_by(PreferenceMemory.last_delivered_at.desc(), PreferenceMemory.dish_id)
    ).first()
    if row is None:
        return None
    memory, dish = row
    return {
        "dish_id": dish.id,
        "restaurant_id": dish.restaurant_id,
        "delivered_quantity": str(memory.delivered_quantity),
    }


def _median_coordinates(db: Session, city: str) -> tuple[float, float]:
    rows = db.scalars(select(Restaurant).where(Restaurant.city == city).order_by(Restaurant.id)).all()
    if not rows:
        raise DomainError("CATALOGUE_UNAVAILABLE", "No catalogue is seeded for this city.", 503)
    return (
        float(statistics.median(float(row.lat) for row in rows)),
        float(statistics.median(float(row.lng) for row in rows)),
    )


def _new_profile(db: Session, user: User, profile: ProfileInput) -> Profile:
    record = Profile(
        user_id=user.id,
        diet=profile.diet,
        city=profile.city,
        default_budget=profile.budget,
        version=1,
    )
    db.add(record)
    for slug in profile.allergens:
        db.add(ProfileAllergen(user_id=user.id, slug=slug))
    return record


def provision_user(
    db: Session,
    profile: ProfileInput,
    *,
    kind: str,
    email: str | None = None,
    password: str | None = None,
    settings: Settings | None = None,
) -> User:
    settings = settings or get_settings()
    if kind not in {"member", "eval"}:
        raise ValueError("unsupported user kind")
    normalized_email = email.lower().strip() if email else None
    if kind == "member" and (not normalized_email or not password):
        raise ValueError("member credentials are required")
    if kind == "eval" and (normalized_email or password):
        raise ValueError("evaluation users do not have credentials")
    if normalized_email and db.scalar(select(User.id).where(User.email_normalized == normalized_email)):
        raise DomainError("EMAIL_IN_USE", "Unable to create account with those credentials.", 409)

    user = User(
        kind=kind,
        email_normalized=normalized_email,
        password_hash=hash_password(password) if password else None,
        expires_at=(datetime.now(UTC) + timedelta(days=settings.eval_retention_days)) if kind == "eval" else None,
    )
    db.add(user)
    db.flush()
    profile_record = _new_profile(db, user, profile)
    address_id = None
    if kind == "eval":
        lat, lng = _median_coordinates(db, profile.city)
        address = Address(
            user_id=user.id,
            label="Evaluation fixture",
            address_text=f"Deterministic simulated delivery point for {profile.city}",
            city=profile.city,
            lat=lat,
            lng=lng,
            source="eval_fixture",
            version=1,
            active=True,
        )
        db.add(address)
        db.flush()
        address_id = address.id
        profile_record.active_address_id = address.id
    db.add(Cart(user_id=user.id, address_id=address_id, active_constraints={}, version=1))
    return user


def _issue_member_session_tokens(db: Session, user: User, settings: Settings) -> tuple[str, str]:
    _, access_token = create_session_record(
        db,
        user,
        channel="member",
        scopes={"api", "profile"},
        lifetime_minutes=settings.access_token_minutes,
        settings=settings,
    )
    _, refresh_token = create_session_record(
        db,
        user,
        # Keep the existing database channel constraint unchanged. This
        # session is member-scoped but carries only the refresh capability.
        channel="member",
        scopes={"refresh"},
        lifetime_minutes=settings.refresh_token_minutes,
        settings=settings,
    )
    return access_token, refresh_token


def create_member_session_tokens(
    db: Session, profile: ProfileInput, email: str, password: str, settings: Settings
) -> tuple[str, str]:
    with db.begin():
        user = provision_user(db, profile, kind="member", email=email, password=password, settings=settings)
        return _issue_member_session_tokens(db, user, settings)


def create_member_token(db: Session, profile: ProfileInput, email: str, password: str, settings: Settings) -> str:
    return create_member_session_tokens(db, profile, email, password, settings)[0]


def create_eval_token(db: Session, profile: ProfileInput, settings: Settings) -> str:
    with db.begin():
        user = provision_user(db, profile, kind="eval", settings=settings)
        _, token = create_session_record(
            db,
            user,
            channel="eval",
            scopes={"mcp"},
            lifetime_minutes=settings.eval_token_minutes,
            settings=settings,
        )
    return token


def authenticate_member_session_tokens(db: Session, email: str, password: str, settings: Settings) -> tuple[str, str]:
    user = db.scalar(select(User).where(User.email_normalized == email.lower().strip(), User.kind == "member"))
    if (
        user is None
        or user.password_hash is None
        or user.disabled_at is not None
        or not verify_password(user.password_hash, password)
    ):
        raise DomainError("AUTHENTICATION_FAILED", "Invalid email or password.", 401)
    db.rollback()
    with db.begin():
        return _issue_member_session_tokens(db, user, settings)


def authenticate_member(db: Session, email: str, password: str, settings: Settings) -> str:
    return authenticate_member_session_tokens(db, email, password, settings)[0]


def rotate_member_session_tokens(db: Session, refresh_principal: Principal, settings: Settings) -> tuple[str, str]:
    if refresh_principal.channel != "member" or not refresh_principal.has_scope("refresh"):
        raise DomainError("AUTHENTICATION_FAILED", "Invalid credentials.", 401)
    db.rollback()
    with db.begin():
        refresh_record = db.scalar(
            select(AuthSession)
            .where(
                AuthSession.id == refresh_principal.session_id,
                AuthSession.user_id == refresh_principal.user_id,
                AuthSession.channel == "member",
            )
            .with_for_update()
        )
        user = db.get(User, refresh_principal.user_id)
        now = datetime.now(UTC)
        if (
            refresh_record is None
            or refresh_record.revoked_at is not None
            or refresh_record.expires_at <= now
            or user is None
            or user.kind != "member"
            or user.disabled_at is not None
        ):
            raise DomainError("AUTHENTICATION_FAILED", "Invalid credentials.", 401)
        refresh_record.revoked_at = now
        return _issue_member_session_tokens(db, user, settings)


def issue_mcp_token(
    db: Session,
    principal: Principal,
    channel: str,
    settings: Settings,
    *,
    execution_thread_id: uuid.UUID | None = None,
    execution_generation: uuid.UUID | None = None,
) -> str:
    if principal.channel != "member" or not principal.has_scope("api"):
        raise DomainError("FORBIDDEN", "This credential cannot issue MCP credentials.", 403)
    if channel not in {"external", "genie"}:
        raise DomainError("INVALID_CHANNEL", "Unsupported credential channel.", 422)
    with db.begin():
        parent = db.scalar(
            select(AuthSession)
            .where(
                AuthSession.id == principal.session_id,
                AuthSession.user_id == principal.user_id,
                AuthSession.channel == "member",
            )
            .with_for_update()
        )
        user = db.get(User, principal.user_id)
        now = datetime.now(UTC)
        if (
            parent is None
            or parent.revoked_at is not None
            or parent.expires_at <= now
            or user is None
            or user.kind != "member"
            or user.disabled_at is not None
        ):
            raise DomainError("AUTHENTICATION_FAILED", "Invalid credentials.", 401)
        _, token = create_session_record(
            db,
            user,
            channel=channel,
            scopes={"mcp"},
            lifetime_minutes=settings.access_token_minutes,
            parent_session_id=principal.session_id,
            max_expires_at=parent.expires_at,
            execution_thread_id=execution_thread_id,
            execution_generation=execution_generation,
            settings=settings,
        )
    return token


def profile_view(db: Session, user_id: uuid.UUID) -> dict:
    profile = db.get(Profile, user_id)
    if profile is None:
        raise DomainError("NOT_FOUND", "Profile not found.", 404)
    allergens = db.scalars(
        select(ProfileAllergen.slug).where(ProfileAllergen.user_id == user_id).order_by(ProfileAllergen.slug)
    ).all()
    return {
        "user_id": user_id,
        "diet": profile.diet,
        "allergens": list(allergens),
        "city": profile.city,
        "budget": profile.default_budget,
        "version": profile.version,
        "address_id": profile.active_address_id,
    }


def address_view(address: Address) -> dict:
    return {
        "id": address.id,
        "label": address.label,
        "address_text": address.address_text,
        "city": address.city,
        "recipient_name": address.recipient_name,
        "mobile_number": address.mobile_number,
        "house_flat_number": address.house_flat_number,
        "building_society_name": address.building_society_name,
        "street_locality": address.street_locality,
        "landmark": address.landmark,
        "state": address.state,
        "postal_code": address.postal_code,
        "lat": float(address.lat),
        "lng": float(address.lng),
        "version": address.version,
        "source": address.source,
        "active": address.active,
        "estimate_precision": "city_approximate",
    }


def list_addresses(db: Session, user_id: uuid.UUID) -> list[dict]:
    return [
        address_view(item)
        for item in db.scalars(
            select(Address).where(Address.user_id == user_id, Address.active.is_(True)).order_by(Address.id)
        ).all()
    ]


def update_profile(db: Session, user_id: uuid.UUID, patch: ProfilePatch) -> dict:
    with db.begin():
        profile = db.scalar(select(Profile).where(Profile.user_id == user_id).with_for_update())
        cart = db.scalar(select(Cart).where(Cart.user_id == user_id).with_for_update())
        if profile is None or cart is None:
            raise DomainError("NOT_FOUND", "Profile not found.", 404)
        if profile.version != patch.expected_version:
            raise DomainError(
                "PROFILE_CHANGED",
                "Profile changed. Reload and retry.",
                409,
                {"version": profile.version},
            )
        if patch.diet is not None:
            profile.diet = patch.diet
        if patch.city is not None and patch.city != profile.city:
            profile.city = patch.city
            profile.active_address_id = None
            cart.address_id = None
        if patch.clear_budget:
            profile.default_budget = None
        elif patch.budget is not None:
            profile.default_budget = patch.budget
        if patch.allergens is not None:
            db.execute(delete(ProfileAllergen).where(ProfileAllergen.user_id == user_id))
            for slug in patch.allergens:
                db.add(ProfileAllergen(user_id=user_id, slug=slug))
        profile.version += 1
        cart.version += 1
        cart.default_override_limit = None
    return profile_view(db, user_id)


def add_address(db: Session, user_id: uuid.UUID, payload: AddressCreate) -> dict:
    with db.begin():
        profile = db.scalar(select(Profile).where(Profile.user_id == user_id).with_for_update())
        if profile is None:
            raise DomainError("NOT_FOUND", "Profile not found.", 404)
        if payload.city != profile.city:
            raise DomainError("CITY_MISMATCH", "Address city must match the profile city.", 422)
        if payload.address_text is None and not all(
            getattr(payload, field) for field in (
                "recipient_name", "mobile_number", "house_flat_number", "building_society_name",
                "street_locality", "state", "postal_code",
            )
        ):
            raise DomainError("INVALID_ADDRESS", "Complete the required delivery address fields.")
        # New structured addresses deliberately use only a supported city-level
        # estimate. Preserve coordinates from legacy/evaluation API callers so
        # existing fixtures remain stable; the web form never accepts them.
        lat, lng = (
            (float(payload.lat), float(payload.lng))
            if payload.address_text is not None and payload.lat is not None and payload.lng is not None
            else _median_coordinates(db, payload.city)
        )
        address_text = payload.address_text or ", ".join(
            part for part in (
                payload.house_flat_number,
                payload.building_society_name,
                payload.street_locality,
                payload.landmark,
                payload.city,
                payload.state,
                payload.postal_code,
            ) if part
        )
        address = Address(
            user_id=user_id,
            label=payload.label,
            address_text=address_text,
            city=payload.city,
            recipient_name=payload.recipient_name,
            mobile_number=payload.mobile_number,
            house_flat_number=payload.house_flat_number,
            building_society_name=payload.building_society_name,
            street_locality=payload.street_locality,
            landmark=payload.landmark,
            state=payload.state,
            postal_code=payload.postal_code,
            lat=lat,
            lng=lng,
            source="user",
            active=True,
        )
        db.add(address)
        db.flush()
    return address_view(address)


def update_address(db: Session, user_id: uuid.UUID, address_id: uuid.UUID, payload: AddressUpdate) -> dict:
    with db.begin():
        address = db.scalar(
            select(Address)
            .where(Address.id == address_id, Address.user_id == user_id, Address.active.is_(True))
            .with_for_update()
        )
        if address is None:
            raise DomainError("NOT_FOUND", "Address not found.", 404)
        if address.version != payload.expected_version:
            raise DomainError(
                "ADDRESS_CHANGED", "Address changed. Reload and retry.", 409, {"version": address.version}
            )
        if payload.city != address.city:
            profile = db.get(Profile, user_id)
            if profile is None or payload.city != profile.city:
                raise DomainError("CITY_MISMATCH", "Address city must match the profile city.", 422)
        lat, lng = _median_coordinates(db, payload.city)
        address.label = payload.label
        address.city = payload.city
        address.recipient_name = payload.recipient_name
        address.mobile_number = payload.mobile_number
        address.house_flat_number = payload.house_flat_number
        address.building_society_name = payload.building_society_name
        address.street_locality = payload.street_locality
        address.landmark = payload.landmark
        address.state = payload.state
        address.postal_code = payload.postal_code
        address.address_text = payload.address_text or ", ".join(
            part
            for part in (
                payload.house_flat_number,
                payload.building_society_name,
                payload.street_locality,
                payload.landmark,
                payload.city,
                payload.state,
                payload.postal_code,
            )
            if part
        )
        address.lat, address.lng = lat, lng
        address.version += 1
    return address_view(address)


def delete_address(db: Session, user_id: uuid.UUID, address_id: uuid.UUID) -> None:
    with db.begin():
        profile = db.scalar(select(Profile).where(Profile.user_id == user_id).with_for_update())
        address = db.scalar(
            select(Address)
            .where(Address.id == address_id, Address.user_id == user_id, Address.active.is_(True))
            .with_for_update()
        )
        cart = db.scalar(select(Cart).where(Cart.user_id == user_id).with_for_update())
        if profile is None or address is None or cart is None:
            raise DomainError("NOT_FOUND", "Address not found.", 404)
        if profile.active_address_id == address.id or cart.address_id == address.id:
            raise DomainError("ACTIVE_ADDRESS", "Select another delivery address before deleting this one.", 409)
        address.active = False
        address.version += 1


def select_address(db: Session, user_id: uuid.UUID, address_id: uuid.UUID, expected_version: int) -> dict:
    with db.begin():
        profile = db.scalar(select(Profile).where(Profile.user_id == user_id).with_for_update())
        address = db.scalar(
            select(Address).where(Address.id == address_id, Address.user_id == user_id, Address.active.is_(True))
        )
        cart = db.scalar(select(Cart).where(Cart.user_id == user_id).with_for_update())
        if profile is None or address is None or cart is None:
            raise DomainError("NOT_FOUND", "Address not found.", 404)
        if profile.version != expected_version:
            raise DomainError("PROFILE_CHANGED", "Profile changed. Reload and retry.", 409)
        if address.city != profile.city:
            raise DomainError("CITY_MISMATCH", "Address city must match the profile city.", 422)
        profile.active_address_id = address.id
        profile.version += 1
        cart.address_id = address.id
        cart.version += 1
    return profile_view(db, user_id)


def cleanup_expired_eval_accounts(db: Session, settings: Settings | None = None, batch_size: int = 100) -> int:
    settings = settings or get_settings()
    with db.begin():
        users = db.scalars(
            select(User)
            .where(User.kind == "eval", User.expires_at < datetime.now(UTC))
            .order_by(User.expires_at, User.id)
            .limit(min(max(batch_size, 1), 1000))
            .with_for_update(skip_locked=True)
        ).all()
        count = len(users)
        for user in users:
            db.delete(user)
    return count
