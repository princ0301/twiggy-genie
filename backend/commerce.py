"""Shared deterministic commerce policy and transactional services.

REST and the future MCP commerce adapter call these functions.  No model text,
restaurant description or caller supplied user identity participates in policy.
"""

from __future__ import annotations

import hashlib
import math
import os
import secrets
import uuid
from base64 import urlsafe_b64decode, urlsafe_b64encode
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from backend.auth import Principal
from backend.models import (
    ActionChallenge,
    Address,
    ApprovalAction,
    AuthSession,
    Cart,
    CartItem,
    Confirmation,
    Conversation,
    Dish,
    DishAllergen,
    GenieApproval,
    MutationReceipt,
    Order,
    OrderItem,
    Profile,
    ProfileAllergen,
    Restaurant,
    StatusEvent,
    Turn,
    utcnow,
)
from backend.schemas import (
    CartItemInput,
    CartLine,
    CartView,
    Constraints,
    DishView,
    Filters,
    PreviewView,
    RestaurantView,
)
from backend.service import DomainError

DIET_ALLOWED: dict[str, set[str]] = {
    "veg": {"veg"},
    "jain": {"veg"},
    "eggetarian": {"veg", "egg"},
    "nonveg": {"veg", "egg", "nonveg"},
}
DIET_CANONICAL = {
    frozenset({"veg"}): "veg",
    frozenset({"veg", "egg"}): "eggetarian",
    frozenset({"veg", "egg", "nonveg"}): "nonveg",
}
EARTH_RADIUS_KM = 6371.0
TRAVEL_SPEED_KMH = 20.0
PREVIEW_MINUTES = 5
MAX_QUANTITY = 99


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _stable_json(value: Any) -> str:
    import json

    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def catalogue_revision(db: Session) -> str:
    """Return a deterministic revision for cursor dependency binding."""
    restaurants = db.execute(
        select(
            Restaurant.id,
            Restaurant.name,
            Restaurant.city,
            Restaurant.cuisine,
            Restaurant.lat,
            Restaurant.lng,
            Restaurant.rating,
            Restaurant.open_hours,
            Restaurant.is_open,
            Restaurant.price_band,
        ).order_by(Restaurant.id)
    ).all()
    dishes = db.execute(
        select(
            Dish.id,
            Dish.restaurant_id,
            Dish.name,
            Dish.veg_type,
            Dish.jain_friendly,
            Dish.price,
            Dish.spice_level,
            Dish.prep_minutes,
            Dish.rating,
        ).order_by(Dish.id)
    ).all()
    allergens = db.execute(
        select(DishAllergen.dish_id, DishAllergen.slug).order_by(DishAllergen.dish_id, DishAllergen.slug)
    ).all()
    revision_payload = {
        "restaurants": [list(row) for row in restaurants],
        "dishes": [list(row) for row in dishes],
        "dish_allergens": [list(row) for row in allergens],
    }
    return hashlib.sha256(_stable_json(revision_payload).encode()).hexdigest()


def _handle_key() -> bytes:
    secret = os.getenv("CONFIRMATION_ENCRYPTION_KEY", "development-only-confirmation-key-change-me")
    return hashlib.sha256(secret.encode("utf-8")).digest()


def _seal_handle(value: str) -> str:
    nonce = secrets.token_bytes(12)
    ciphertext = AESGCM(_handle_key()).encrypt(nonce, value.encode("utf-8"), None)
    return urlsafe_b64encode(nonce + ciphertext).decode("ascii")


def _open_handle(value: str) -> str:
    try:
        raw = urlsafe_b64decode(value.encode("ascii"))
        return AESGCM(_handle_key()).decrypt(raw[:12], raw[12:], None).decode("utf-8")
    except Exception as exc:
        raise DomainError("ACK_INVALID", "The confirmation handle is unavailable.", 409) from exc


def _utc(value: datetime) -> datetime:
    """Normalize database timestamps from drivers that return naive UTC values."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _haversine(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    if not all(math.isfinite(v) for v in (lat1, lng1, lat2, lng2)):
        raise ValueError("coordinates must be finite")
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlng / 2) ** 2
    return EARTH_RADIUS_KM * 2 * math.asin(min(1.0, math.sqrt(a)))


def eta_minutes(restaurant: Restaurant, address: Address | None, prep_minutes: int) -> int | None:
    if address is None or address.city != restaurant.city:
        return None
    travel = math.ceil(
        60
        * _haversine(float(restaurant.lat), float(restaurant.lng), float(address.lat), float(address.lng))
        / TRAVEL_SPEED_KMH
    )
    return int(prep_minutes + travel)


def _eta_allowed(restaurant: Restaurant, address: Address | None, prep_minutes: int, maximum: int | None) -> bool:
    if maximum is None:
        return True
    value = eta_minutes(restaurant, address, prep_minutes)
    return value is not None and value <= maximum


def _allergen_map(db: Session, dish_ids: Iterable[str]) -> dict[str, list[str]]:
    ids = list(dish_ids)
    if not ids:
        return {}
    rows = db.execute(select(DishAllergen.dish_id, DishAllergen.slug).where(DishAllergen.dish_id.in_(ids))).all()
    result: dict[str, list[str]] = {}
    for dish_id, slug in rows:
        result.setdefault(dish_id, []).append(slug)
    for values in result.values():
        values.sort()
    return result


def _profile_context(db: Session, user_id: uuid.UUID, *, lock: bool = False) -> tuple[Profile, set[str], Cart]:
    profile_query = select(Profile).where(Profile.user_id == user_id)
    cart_query = select(Cart).where(Cart.user_id == user_id)
    if lock:
        profile_query = profile_query.with_for_update()
        cart_query = cart_query.with_for_update()
    profile = db.scalar(profile_query)
    cart = db.scalar(cart_query)
    if profile is None or cart is None:
        raise DomainError("NOT_FOUND", "Cart not found.", 404)
    allergens = set(db.scalars(select(ProfileAllergen.slug).where(ProfileAllergen.user_id == user_id)).all())
    return profile, allergens, cart


def _constraint_dict(value: Constraints | dict[str, Any] | None) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, Constraints):
        return value.model_dump(exclude_none=True)
    return {key: val for key, val in value.items() if val is not None}


def _constraint_patch(value: Constraints) -> dict[str, Any]:
    """Preserve explicit nulls for an authorized revision proposal.

    ``None`` means remove a request-level restriction.  This is intentionally
    separate from ordinary cart constraints, where omitted/null values are not
    allowed to widen policy implicitly.
    """
    return value.model_dump(exclude_none=False, exclude_unset=True)


def _combine_diet(profile_diet: str, requested: str | None, persisted: str | None) -> str:
    allowed = DIET_ALLOWED[profile_diet]
    for diet in (persisted, requested):
        if diet:
            allowed = allowed & DIET_ALLOWED[diet]
    if not allowed:
        raise DomainError("DIET_BLOCKED", "The requested diet conflicts with the profile.")
    if allowed == {"veg"}:
        return "jain" if profile_diet == "jain" or requested == "jain" or persisted == "jain" else "veg"
    return DIET_CANONICAL.get(frozenset(allowed), "nonveg")


def effective_constraints(
    profile: Profile,
    profile_allergens: set[str],
    persisted: dict[str, Any] | None = None,
    requested: Constraints | dict[str, Any] | None = None,
) -> Constraints:
    current = persisted or {}
    incoming = _constraint_dict(requested)
    diet = _combine_diet(profile.diet, incoming.get("diet"), current.get("diet"))
    excluded = sorted(
        profile_allergens | set(current.get("exclude_allergens", [])) | set(incoming.get("exclude_allergens", []))
    )
    override_limit = current.get("default_override_limit")
    base_budget = profile.default_budget if override_limit is None else override_limit
    limits = [
        value for value in (base_budget, current.get("max_total"), incoming.get("max_total")) if value is not None
    ]
    min_spice_values = [value for value in (current.get("min_spice"), incoming.get("min_spice")) if value is not None]
    max_spice_values = [value for value in (current.get("max_spice"), incoming.get("max_spice")) if value is not None]
    eta_values = [
        value for value in (current.get("max_eta_minutes"), incoming.get("max_eta_minutes")) if value is not None
    ]
    min_spice = max(min_spice_values) if min_spice_values else None
    max_spice = min(max_spice_values) if max_spice_values else None
    if min_spice is not None and max_spice is not None and min_spice > max_spice:
        raise DomainError("SPICE_MISMATCH", "The spice constraints do not overlap.")
    return Constraints(
        diet=cast(Any, diet),
        exclude_allergens=excluded,
        max_total=min(limits) if limits else None,
        min_spice=min_spice,
        max_spice=max_spice,
        max_eta_minutes=min(eta_values) if eta_values else None,
    )


def _dish_allowed(dish: Dish, allergens: list[str], constraints: Any) -> bool:
    diet = constraints.diet or "nonveg"
    if dish.veg_type not in DIET_ALLOWED[diet]:
        return False
    if constraints.diet == "jain" and not dish.jain_friendly:
        return False
    if set(allergens) & set(constraints.exclude_allergens):
        return False
    max_price = getattr(constraints, "max_price", None)
    if max_price is not None and dish.price > max_price:
        return False
    if constraints.min_spice is not None and dish.spice_level < constraints.min_spice:
        return False
    if constraints.max_spice is not None and dish.spice_level > constraints.max_spice:
        return False
    return True


def _violations(
    lines: list[tuple[Dish, list[str], int]],
    restaurant: Restaurant | None,
    address: Address | None,
    constraints: Any,
) -> list[dict[str, Any]]:
    diet = constraints.diet or "nonveg"
    diet_bad = [
        dish.id
        for dish, _, _ in lines
        if dish.veg_type not in DIET_ALLOWED[diet] or (diet == "jain" and not dish.jain_friendly)
    ]
    allergen_bad = [dish.id for dish, allergens, _ in lines if set(allergens) & set(constraints.exclude_allergens)]
    spice_bad = [
        dish.id
        for dish, _, _ in lines
        if (constraints.min_spice is not None and dish.spice_level < constraints.min_spice)
        or (constraints.max_spice is not None and dish.spice_level > constraints.max_spice)
    ]
    total = sum(dish.price * qty for dish, _, qty in lines)
    result: list[dict[str, Any]] = []
    if diet_bad:
        result.append({"code": "DIET_BLOCKED", "dish_ids": diet_bad})
    if allergen_bad:
        result.append({"code": "ALLERGEN_BLOCKED", "dish_ids": allergen_bad})
    if constraints.max_total is not None and total > constraints.max_total:
        result.append({"code": "BUDGET_EXCEEDED", "dish_ids": [dish.id for dish, _, _ in lines]})
    if spice_bad:
        result.append({"code": "SPICE_MISMATCH", "dish_ids": spice_bad})
    if restaurant is not None and not restaurant.is_open:
        result.append({"code": "CLOSED", "dish_ids": [dish.id for dish, _, _ in lines]})
    if restaurant is not None and address is not None and address.city != restaurant.city:
        result.append({"code": "CITY_MISMATCH", "dish_ids": [dish.id for dish, _, _ in lines]})
    if restaurant is not None and address is not None and lines:
        eta = max(eta_minutes(restaurant, address, dish.prep_minutes) or 0 for dish, _, _ in lines)
        if constraints.max_eta_minutes is not None and eta > constraints.max_eta_minutes:
            result.append({"code": "ETA_EXCEEDED", "dish_ids": [dish.id for dish, _, _ in lines]})
    return result


def _cart_payload(
    db: Session, profile: Profile, allergens: set[str], cart: Cart, *, constraints: Constraints | None = None
) -> dict[str, Any]:
    items = db.scalars(select(CartItem).where(CartItem.cart_id == cart.id).order_by(CartItem.dish_id)).all()
    dishes = {
        dish.id: dish for dish in db.scalars(select(Dish).where(Dish.id.in_([item.dish_id for item in items]))).all()
    }
    allergen_map = _allergen_map(db, dishes)
    restaurant = db.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None
    address = db.get(Address, cart.address_id) if cart.address_id else None
    effective = constraints or effective_constraints(
        profile, allergens, {**cart.active_constraints, "default_override_limit": cart.default_override_limit}
    )
    lines = [
        (dishes[item.dish_id], allergen_map.get(item.dish_id, []), item.quantity)
        for item in items
        if item.dish_id in dishes
    ]
    total = sum(dish.price * qty for dish, _, qty in lines)
    eta = (
        max((eta_minutes(restaurant, address, dish.prep_minutes) or 0 for dish, _, _ in lines), default=None)
        if restaurant
        else None
    )
    output_lines = [
        CartLine(
            dish_id=dish.id,
            name=dish.name,
            quantity=qty,
            unit_price=dish.price,
            line_total=dish.price * qty,
            veg_type=cast(Any, dish.veg_type),
            jain_friendly=dish.jain_friendly,
            allergens=als,
            spice_level=dish.spice_level,
        ).model_dump()
        for dish, als, qty in lines
    ]
    return {
        "cart_id": str(cart.id),
        "version": cart.version,
        "restaurant_id": cart.restaurant_id,
        "items": output_lines,
        "total": total,
        "currency": "INR",
        "eta_minutes": eta,
        "constraints": Constraints(
            **{k: v for k, v in effective.model_dump().items() if k in Constraints.model_fields}
        ).model_dump(),
        "applied": {
            "diet": effective.diet,
            "excluded_allergens": effective.exclude_allergens,
            "effective_limit": effective.max_total,
            "max_eta_minutes": effective.max_eta_minutes,
            "min_spice": effective.min_spice,
            "max_spice": effective.max_spice,
        },
        "violations": _violations(lines, restaurant, address, effective),
    }


def view_cart(db: Session, user_id: uuid.UUID) -> dict[str, Any]:
    profile, allergens, cart = _profile_context(db, user_id)
    return _cart_payload(db, profile, allergens, cart)


def assert_atomic_execution_fence(
    db: Session,
    principal: Principal,
    thread_id: uuid.UUID | str | None,
    execution_generation: uuid.UUID | str | None,
    *,
    allow_browser_placement_exemption: bool = False,
) -> None:
    """Validate turn ownership while holding the conversation row lock.

    This function must be called inside the same transaction as the mutation.
    A newer attempt cannot supersede the reservation between this check and a
    cart/confirmation write because both attempts lock the conversation first.
    """

    if principal.channel != "genie":
        return
    if thread_id is None or execution_generation is None:
        session = db.get(AuthSession, principal.session_id)
        thread_id = session.execution_thread_id if session else None
        execution_generation = session.execution_generation if session else None
    if thread_id is None or execution_generation is None:
        if allow_browser_placement_exemption:
            # Browser-approved placement receives a short-lived delegated
            # Genie token outside a running turn. The caller must still pass
            # the exact GenieApproval checks below in place_order.
            return
        raise DomainError("TURN_SUPERSEDED", "This Genie credential is not bound to an active turn.", 409)
    try:
        conversation_id = uuid.UUID(str(thread_id))
        generation = uuid.UUID(str(execution_generation))
    except (TypeError, ValueError) as exc:
        raise DomainError("FORBIDDEN", "Invalid execution fence.", 403) from exc
    conversation = db.scalar(
        select(Conversation)
        .where(Conversation.id == conversation_id, Conversation.user_id == principal.user_id)
        .with_for_update()
    )
    turn = db.scalar(
        select(Turn)
        .where(Turn.conversation_id == conversation_id, Turn.execution_generation == generation)
        .with_for_update()
    )
    recovery = (conversation.graph_checkpoint or {}).get("recovery", {}) if conversation else {}
    if (
        conversation is None
        or turn is None
        or turn.execution_status != "in_progress"
        or recovery.get("execution_generation") != str(generation)
        or recovery.get("status") != "in_progress"
    ):
        raise DomainError("TURN_SUPERSEDED", "This turn no longer owns the conversation.", 409)


def _validate_request_id(
    db: Session, user_id: uuid.UUID, operation: str, request_id: str | None, payload: Any
) -> dict[str, Any] | None:
    if not request_id:
        return None
    digest = _digest(_stable_json(payload))
    from backend.models import MutationReceipt

    receipt = db.scalar(
        select(MutationReceipt)
        .where(
            MutationReceipt.user_id == user_id,
            MutationReceipt.operation == operation,
            MutationReceipt.request_id == request_id,
        )
        .with_for_update()
    )
    if receipt:
        if receipt.expires_at is not None and _utc(receipt.expires_at) <= datetime.now(UTC):
            db.delete(receipt)
            db.flush()
        else:
            if receipt.input_digest != digest:
                raise DomainError("REQUEST_ID_CONFLICT", "Request ID was already used with different arguments.", 409)
            return {"cart_id": uuid.UUID(receipt.result_reference)}
    db.add(
        MutationReceipt(
            user_id=user_id,
            operation=operation,
            request_id=request_id,
            input_digest=digest,
            result_reference="",
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
    )
    return None


def _save_receipt(db: Session, user_id: uuid.UUID, operation: str, request_id: str | None, cart: Cart) -> None:
    if request_id:
        from backend.models import MutationReceipt

        row = db.scalar(
            select(MutationReceipt).where(
                MutationReceipt.user_id == user_id,
                MutationReceipt.operation == operation,
                MutationReceipt.request_id == request_id,
            )
        )
        if row:
            row.result_reference = str(cart.id)


def mutate_cart(
    db: Session,
    user_id: uuid.UUID,
    payload: CartItemInput,
    *,
    principal: Principal | None = None,
    thread_id: uuid.UUID | str | None = None,
    execution_generation: uuid.UUID | str | None = None,
) -> dict[str, Any]:
    with db.begin():
        if principal is not None:
            assert_atomic_execution_fence(db, principal, thread_id, execution_generation)
        profile, allergens, cart = _profile_context(db, user_id, lock=True)
        replay = _validate_request_id(db, user_id, "cart", payload.request_id, payload.model_dump())
        if replay:
            replay_cart = db.get(Cart, replay["cart_id"])
            assert replay_cart is not None
            return _cart_payload(db, profile, allergens, replay_cart)
        if payload.expected_version is not None and cart.version != payload.expected_version:
            raise DomainError("CART_CHANGED", "Cart changed. Reload and retry.", 409, {"current_version": cart.version})
        requested = _constraint_dict(payload.constraints)
        effective = effective_constraints(
            profile,
            allergens,
            {**cart.active_constraints, "default_override_limit": cart.default_override_limit},
            requested,
        )
        dish = db.get(Dish, payload.dish_id)
        if dish is None:
            raise DomainError("NOT_FOUND", "Dish not found.", 404)
        restaurant = db.get(Restaurant, dish.restaurant_id)
        if restaurant is None:
            raise DomainError("NOT_FOUND", "Dish not found.", 404)
        allergen_map = _allergen_map(db, [dish.id])
        if payload.operation not in {"remove", "replace"} and not _dish_allowed(
            dish, allergen_map.get(dish.id, []), effective
        ):
            if set(allergen_map.get(dish.id, [])) & set(effective.exclude_allergens):
                raise DomainError("ALLERGEN_BLOCKED", "Dish contains an excluded allergen.")
            if dish.veg_type not in DIET_ALLOWED[effective.diet or "nonveg"] or (
                effective.diet == "jain" and not dish.jain_friendly
            ):
                raise DomainError("DIET_BLOCKED", "Dish does not satisfy the diet.")
            raise DomainError("INVALID_INPUT", "Dish does not satisfy the requested constraints.")
        if cart.restaurant_id and cart.restaurant_id != dish.restaurant_id:
            if payload.operation != "replace":
                raise DomainError("MIXED_RESTAURANT", "A cart can contain one restaurant only.", 409)
        existing = {
            item.dish_id: item
            for item in db.scalars(select(CartItem).where(CartItem.cart_id == cart.id).with_for_update()).all()
        }
        if payload.operation == "remove":
            if payload.dish_id in existing:
                db.delete(existing[payload.dish_id])
        elif payload.operation == "replace":
            target_id = payload.replacement_dish_id
            if not target_id or target_id == payload.dish_id or payload.dish_id not in existing:
                raise DomainError("INVALID_INPUT", "Replacement requires an existing source and a distinct target.")
            target = db.get(Dish, target_id)
            if target is None or target.restaurant_id != dish.restaurant_id:
                raise DomainError("NOT_FOUND", "Replacement dish not found.", 404)
            target_als = _allergen_map(db, [target.id]).get(target.id, [])
            if not _dish_allowed(target, target_als, effective):
                raise DomainError(
                    "DIET_BLOCKED"
                    if target.veg_type not in DIET_ALLOWED[effective.diet or "nonveg"]
                    else "ALLERGEN_BLOCKED",
                    "Replacement dish is not eligible.",
                )
            qty = existing[payload.dish_id].quantity if payload.quantity is None else payload.quantity
            db.delete(existing[payload.dish_id])
            projected_quantity = qty + (existing[target_id].quantity if target_id in existing else 0)
            if projected_quantity > MAX_QUANTITY:
                raise DomainError("INVALID_INPUT", "Replacement quantity must be between 1 and 99.")
            if target_id in existing:
                existing[target_id].quantity = projected_quantity
            else:
                db.add(CartItem(cart_id=cart.id, restaurant_id=target.restaurant_id, dish_id=target.id, quantity=qty))
            cart.restaurant_id = target.restaurant_id
        else:
            line = existing.get(payload.dish_id)
            requested_quantity = payload.quantity if payload.quantity is not None else 1
            quantity = (
                requested_quantity
                if payload.operation == "set"
                else (line.quantity + requested_quantity if line else requested_quantity)
            )
            if quantity < 1 or quantity > MAX_QUANTITY:
                raise DomainError("INVALID_INPUT", "Quantity must be between 1 and 99.")
            if line:
                line.quantity = quantity
            else:
                db.add(CartItem(cart_id=cart.id, restaurant_id=dish.restaurant_id, dish_id=dish.id, quantity=quantity))
            cart.restaurant_id = dish.restaurant_id
        # Persist only canonical restrictions.  Ordinary cart mutations can
        # tighten an explicit restriction, but can never widen one.  Profile
        # defaults remain separate from explicit cart caps and authorized
        # default overrides.
        canonical = dict(cart.active_constraints)
        for key in ("diet", "max_total", "min_spice", "max_spice", "max_eta_minutes"):
            if key not in requested:
                continue
            incoming = requested[key]
            current = canonical.get(key)
            if key in {"max_total", "max_spice", "max_eta_minutes"} and current is not None:
                canonical[key] = min(current, incoming)
            elif key == "min_spice" and current is not None:
                canonical[key] = max(current, incoming)
            elif key == "diet":
                canonical[key] = effective.diet
            else:
                canonical[key] = incoming
        if "exclude_allergens" in requested or "exclude_allergens" in canonical:
            canonical["exclude_allergens"] = effective.exclude_allergens
        cart.active_constraints = canonical
        cart.version += 1
        db.flush()
        result = _cart_payload(db, profile, allergens, cart, constraints=effective)
        if payload.operation != "remove" and result["violations"]:
            raise DomainError(result["violations"][0]["code"], "The complete basket violates an active constraint.")
        _save_receipt(db, user_id, "cart", payload.request_id, cart)
        return result


def reset_cart(db: Session, user_id: uuid.UUID, expected_version: int) -> dict[str, Any]:
    with db.begin():
        profile, allergens, cart = _profile_context(db, user_id, lock=True)
        if cart.version != expected_version:
            raise DomainError("CART_CHANGED", "Cart changed. Reload and retry.", 409)
        db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
        cart.restaurant_id = None
        cart.active_constraints = {}
        cart.default_override_limit = None
        cart.version += 1
        return _cart_payload(db, profile, allergens, cart)


def _challenge_token() -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    return token, _digest(token)


def create_constraint_challenge(
    db: Session,
    principal: Principal,
    expected_version: int,
    patch: Constraints,
    *,
    purpose: str = "constraint_revision",
    thread_id: uuid.UUID | str | None = None,
    execution_generation: uuid.UUID | str | None = None,
) -> dict[str, Any]:
    if patch.diet is not None or patch.exclude_allergens:
        raise DomainError("FORBIDDEN", "Diet and allergen restrictions cannot be revised.", 403)
    with db.begin():
        assert_atomic_execution_fence(db, principal, thread_id, execution_generation)
        _, _, cart = _profile_context(db, principal.user_id, lock=True)
        if cart.version != expected_version:
            raise DomainError("CART_CHANGED", "Cart changed. Reload and retry.", 409)
        token, digest = _challenge_token()
        expires = datetime.now(UTC) + timedelta(minutes=PREVIEW_MINUTES)
        challenge_channel = principal.channel
        challenge_session = str(principal.session_id)
        if principal.channel == "genie":
            delegated = db.get(AuthSession, principal.session_id)
            if delegated is None or delegated.parent_session_id is None:
                raise DomainError("FORBIDDEN", "Genie approval has no active browser parent.", 403)
            challenge_channel = "member"
            challenge_session = str(delegated.parent_session_id)
        db.add(
            ActionChallenge(
                nonce_digest=digest,
                user_id=principal.user_id,
                cart_id=cart.id,
                cart_version=cart.version,
                confirmation_digest=None,
                purpose=purpose,
                channel=challenge_channel,
                session_binding=challenge_session,
                proposal=_constraint_patch(patch),
                proposed_limit=patch.max_total,
                normalized_patch=_constraint_patch(patch),
                expires_at=expires,
            )
        )
    return {"action_nonce": token, "expires_at": expires.isoformat(), "cart_version": cart.version}


def _consume_challenge(
    db: Session,
    principal: Principal,
    token: str,
    purpose: str,
    cart: Cart,
) -> ActionChallenge:
    challenge = db.scalar(
        select(ActionChallenge)
        .where(ActionChallenge.nonce_digest == _digest(token), ActionChallenge.user_id == principal.user_id)
        .with_for_update()
    )
    if challenge is None or challenge.purpose != purpose:
        raise DomainError("ACK_INVALID", "Action nonce is invalid.", 409)
    if challenge.consumed_at is not None or _utc(challenge.expires_at) <= datetime.now(UTC):
        raise DomainError("ACK_EXPIRED", "Action nonce expired.", 410)
    if challenge.cart_id != cart.id or challenge.cart_version != cart.version:
        raise DomainError("CART_CHANGED", "Cart changed after the action was issued.", 409)
    if challenge.channel != principal.channel or challenge.session_binding != str(principal.session_id):
        raise DomainError("FORBIDDEN", "Action nonce is bound to another session.", 403)
    challenge.consumed_at = utcnow()
    return challenge


def issue_genie_approval_action(
    db: Session, principal: Principal, confirmation_token: str, stage: str
) -> dict[str, Any]:
    """Create a one-use browser challenge for a delegated Genie preview."""
    if principal.channel != "member" or not principal.has_scope("api"):
        raise DomainError("FORBIDDEN", "Only the authenticated browser session can approve Genie.", 403)
    if stage not in {"normal", "high"}:
        raise DomainError("INVALID_INPUT", "Invalid approval stage.")
    with db.begin():
        _profile, _allergens, cart = _profile_context(db, principal.user_id, lock=True)
        confirmation = _load_confirmation(db, principal.user_id, confirmation_token)
        if confirmation.channel != "genie" or confirmation.cart_id != cart.id:
            raise DomainError("CONFIRMATION_INVALID", "This preview is not a Genie checkout.", 409)
        if stage == "high":
            if confirmation.summary.get("total", 0) <= 2000:
                raise DomainError("INVALID_INPUT", "High-value approval is only required above INR 2,000.", 409)
            normal = db.scalar(
                select(GenieApproval).where(
                    GenieApproval.confirmation_digest == confirmation.id_digest,
                    GenieApproval.stage == "normal",
                )
            )
            if normal is None or normal.browser_session_id != principal.session_id:
                raise DomainError("APPROVAL_REQUIRED", "Normal browser approval is required first.", 409)
        existing = db.scalar(
            select(GenieApproval).where(
                GenieApproval.confirmation_digest == confirmation.id_digest,
                GenieApproval.stage == stage,
            )
        )
        if existing is not None:
            raise DomainError("ACK_INVALID", "This approval stage was already recorded.", 409)
        token, _ = _confirmation_token()
        db.add(
            ActionChallenge(
                nonce_digest=_digest(token),
                user_id=principal.user_id,
                cart_id=cart.id,
                cart_version=confirmation.cart_version,
                confirmation_digest=confirmation.id_digest,
                purpose=f"genie_{stage}",
                channel="member",
                session_binding=str(principal.session_id),
                proposal={"confirmation_digest": confirmation.id_digest, "stage": stage},
                expires_at=min(_utc(confirmation.expires_at), datetime.now(UTC) + timedelta(minutes=5)),
            )
        )
        return {"action_nonce": token, "expires_at": confirmation.expires_at.isoformat(), "stage": stage}


def approve_genie_confirmation(
    db: Session, principal: Principal, confirmation_token: str, stage: str, action_nonce: str
) -> dict[str, Any]:
    if principal.channel != "member" or not principal.has_scope("api"):
        raise DomainError("FORBIDDEN", "Only the authenticated browser session can approve Genie.", 403)
    with db.begin():
        _profile, _allergens, cart = _profile_context(db, principal.user_id, lock=True)
        confirmation = _load_confirmation(db, principal.user_id, confirmation_token)
        if confirmation.channel != "genie" or confirmation.cart_id != cart.id:
            raise DomainError("CONFIRMATION_INVALID", "This preview is not a Genie checkout.", 409)
        challenge = _consume_challenge(db, principal, action_nonce, f"genie_{stage}", cart)
        if challenge.confirmation_digest != confirmation.id_digest:
            raise DomainError("ACK_INVALID", "Approval does not match this preview.", 409)
        existing = db.scalar(
            select(GenieApproval).where(
                GenieApproval.confirmation_digest == confirmation.id_digest,
                GenieApproval.stage == stage,
            )
        )
        if existing is None:
            db.add(
                GenieApproval(
                    user_id=principal.user_id,
                    confirmation_digest=confirmation.id_digest,
                    cart_id=confirmation.cart_id,
                    cart_version=confirmation.cart_version,
                    profile_version=confirmation.profile_version,
                    address_id=confirmation.address_id,
                    address_version=confirmation.address_version,
                    stage=stage,
                    browser_session_id=principal.session_id,
                )
            )
        return {"recorded": True, "stage": stage}


def decline_genie_confirmation(db: Session, principal: Principal, confirmation_token: str) -> dict[str, Any]:
    if principal.channel != "member" or not principal.has_scope("api"):
        raise DomainError("FORBIDDEN", "Only the authenticated browser session can decline Genie.", 403)
    with db.begin():
        confirmation = db.scalar(
            select(Confirmation)
            .where(Confirmation.user_id == principal.user_id, Confirmation.id_digest == _digest(confirmation_token))
            .with_for_update()
        )
        if confirmation is None:
            raise DomainError("NOT_FOUND", "Confirmation not found.", 404)
        if confirmation.channel != "genie":
            raise DomainError("CONFIRMATION_INVALID", "This preview is not a Genie checkout.", 409)
        if confirmation.revoked_at is not None:
            return {"revoked": True, "already_revoked": True}
        if confirmation.consumed_at is not None:
            raise DomainError("CONFIRMATION_INVALID", "Confirmation is no longer editable.", 409)
        confirmation.revoked_at = utcnow()
        # Revocation is authoritative: pending browser challenges and already
        # recorded Genie approvals can never survive the declined preview.
        db.execute(delete(ActionChallenge).where(ActionChallenge.confirmation_digest == confirmation.id_digest))
        db.execute(delete(GenieApproval).where(GenieApproval.confirmation_digest == confirmation.id_digest))
        return {"revoked": True, "already_revoked": False}


def apply_constraint_revision(
    db: Session,
    principal: Principal,
    expected_version: int,
    patch: Constraints,
    action_nonce: str,
    *,
    thread_id: uuid.UUID | str | None = None,
    execution_generation: uuid.UUID | str | None = None,
) -> dict[str, Any]:
    if principal.channel == "genie":
        raise DomainError("FORBIDDEN", "Delegated Genie credentials cannot approve revisions.", 403)
    if patch.diet is not None or patch.exclude_allergens:
        raise DomainError("FORBIDDEN", "Diet and allergen restrictions cannot be revised.", 403)
    with db.begin():
        assert_atomic_execution_fence(db, principal, thread_id, execution_generation)
        profile, allergens, cart = _profile_context(db, principal.user_id, lock=True)
        if cart.version != expected_version:
            raise DomainError("CART_CHANGED", "Cart changed. Reload and retry.", 409)
        challenge = _consume_challenge(db, principal, action_nonce, "constraint_revision", cart)
        if _stable_json(challenge.proposal) != _stable_json(_constraint_patch(patch)):
            raise DomainError("ACK_INVALID", "Action proposal does not match.", 409)
        proposed = {**cart.active_constraints, **challenge.proposal}
        effective = effective_constraints(profile, allergens, proposed)
        cart.active_constraints = proposed
        cart.version += 1
        db.execute(update_confirmations_revoke(cart.id))
        db.flush()
        result = _cart_payload(db, profile, allergens, cart, constraints=effective)
        if result["violations"]:
            raise DomainError(result["violations"][0]["code"], "The complete basket violates the revised constraints.")
        return result


def apply_budget_override(
    db: Session,
    principal: Principal,
    expected_version: int,
    new_default_limit: int,
    action_nonce: str,
    *,
    thread_id: uuid.UUID | str | None = None,
    execution_generation: uuid.UUID | str | None = None,
) -> dict[str, Any]:
    if principal.channel == "genie":
        raise DomainError("FORBIDDEN", "Delegated Genie credentials cannot approve overrides.", 403)
    with db.begin():
        assert_atomic_execution_fence(db, principal, thread_id, execution_generation)
        profile, allergens, cart = _profile_context(db, principal.user_id, lock=True)
        if cart.version != expected_version:
            raise DomainError("CART_CHANGED", "Cart changed. Reload and retry.", 409)
        challenge = _consume_challenge(db, principal, action_nonce, "default_override", cart)
        if challenge.proposed_limit != new_default_limit:
            raise DomainError("ACK_INVALID", "Action proposal does not match.", 409)
        explicit = cart.active_constraints.get("max_total")
        if explicit is not None and new_default_limit > explicit:
            raise DomainError("BUDGET_EXCEEDED", "An explicit request cap cannot be relaxed.")
        cart.default_override_limit = new_default_limit
        cart.version += 1
        db.execute(update_confirmations_revoke(cart.id))
        return _cart_payload(db, profile, allergens, cart)


def issue_confirmation_action(db: Session, principal: Principal, confirmation_token: str, stage: str) -> dict[str, Any]:
    if principal.channel != "member" or not principal.has_scope("api"):
        raise DomainError("FORBIDDEN", "Only the authenticated browser session can approve.", 403)
    if stage not in {"normal", "high"}:
        raise DomainError("INVALID_INPUT", "Invalid approval stage.")
    with db.begin():
        _profile, _allergens, cart = _profile_context(db, principal.user_id, lock=True)
        confirmation_digest = _digest(confirmation_token)
        confirmation_probe = db.scalar(
            select(Confirmation).where(
                Confirmation.user_id == principal.user_id,
                Confirmation.id_digest == confirmation_digest,
                Confirmation.cart_id == cart.id,
            )
        )
        if confirmation_probe is None:
            raise DomainError("NOT_FOUND", "Confirmation not found.", 404)
        if cart.version != confirmation_probe.cart_version:
            raise DomainError("CART_CHANGED", "Cart changed after preview.", 409)
        confirmation = _load_confirmation(db, principal.user_id, confirmation_token)
        if confirmation.channel != "member" or confirmation.session_binding != str(principal.session_id):
            raise DomainError("FORBIDDEN", "Confirmation is not bound to this browser session.", 403)
        if stage == "high" and not db.scalar(
            select(ApprovalAction).where(
                ApprovalAction.user_id == principal.user_id,
                ApprovalAction.confirmation_digest == confirmation.id_digest,
                ApprovalAction.kind == "normal",
            )
        ):
            raise DomainError("APPROVAL_REQUIRED", "Normal approval is required first.", 409)
        token, digest = _challenge_token()
        expires = datetime.now(UTC) + timedelta(minutes=PREVIEW_MINUTES)
        db.add(
            ActionChallenge(
                nonce_digest=digest,
                user_id=principal.user_id,
                cart_id=confirmation.cart_id,
                cart_version=confirmation.cart_version,
                confirmation_digest=confirmation.id_digest,
                purpose=f"{stage}_approval",
                channel=principal.channel,
                session_binding=str(principal.session_id),
                proposal={"stage": stage},
                expires_at=expires,
            )
        )
    return {
        "confirmation_id": confirmation_token,
        "stage": stage,
        "action_nonce": token,
        "expires_at": expires.isoformat(),
    }


def approve_confirmation(
    db: Session, principal: Principal, confirmation_token: str, stage: str, action_nonce: str
) -> dict[str, Any]:
    with db.begin():
        _profile, _allergens, cart = _profile_context(db, principal.user_id, lock=True)
        confirmation = _load_confirmation(db, principal.user_id, confirmation_token)
        if confirmation.cart_id != cart.id:
            raise DomainError("NOT_FOUND", "Confirmation not found.", 404)
        challenge = _consume_challenge(db, principal, action_nonce, f"{stage}_approval", cart)
        if challenge.confirmation_digest != confirmation.id_digest:
            raise DomainError("ACK_INVALID", "Action nonce does not match the confirmation.", 409)
        existing = db.scalar(
            select(ApprovalAction).where(
                ApprovalAction.user_id == principal.user_id,
                ApprovalAction.confirmation_digest == confirmation.id_digest,
                ApprovalAction.kind == stage,
            )
        )
        if existing is None:
            db.add(
                ApprovalAction(
                    id=uuid.uuid4(),
                    user_id=principal.user_id,
                    confirmation_digest=confirmation.id_digest,
                    cart_id=cart.id,
                    cart_version=cart.version,
                    kind=stage,
                    source="web_action",
                    action_nonce_digest=_digest(action_nonce),
                    created_at=utcnow(),
                )
            )
        remaining = 1 if stage == "normal" and confirmation.summary.get("total", 0) > 2000 else 0
        return {"recorded": True, "remaining_steps": remaining}


def decline_confirmation(
    db: Session, principal: Principal, confirmation_token: str, action_nonce: str
) -> dict[str, Any]:
    with db.begin():
        _profile, _allergens, cart = _profile_context(db, principal.user_id, lock=True)
        confirmation = _load_confirmation(db, principal.user_id, confirmation_token)
        if confirmation.cart_id != cart.id:
            raise DomainError("NOT_FOUND", "Confirmation not found.", 404)
        challenge = _consume_challenge(db, principal, action_nonce, "normal_approval", cart)
        if challenge.confirmation_digest != confirmation.id_digest:
            raise DomainError("ACK_INVALID", "Action nonce does not match the confirmation.", 409)
        confirmation.revoked_at = utcnow()
        return {"revoked": True}


def pending_actions(db: Session, principal: Principal) -> dict[str, Any]:
    if principal.channel != "member":
        raise DomainError("FORBIDDEN", "Only browser sessions have interactive actions.", 403)
    with db.begin():
        rows = db.execute(
            select(
                Confirmation.id_digest,
                Confirmation.summary,
                Confirmation.handle_ciphertext,
                Confirmation.expires_at,
                Confirmation.address_id,
                Confirmation.address_version,
                ApprovalAction.kind,
            )
            .join(Cart, Cart.id == Confirmation.cart_id)
            .join(Profile, Profile.user_id == Confirmation.user_id)
            .outerjoin(
                ApprovalAction,
                (ApprovalAction.confirmation_digest == Confirmation.id_digest) & (ApprovalAction.kind == "normal"),
            )
            .where(
                Confirmation.user_id == principal.user_id,
                Confirmation.channel == "member",
                Confirmation.session_binding == str(principal.session_id),
                Confirmation.consumed_at.is_(None),
                Confirmation.revoked_at.is_(None),
                Confirmation.expires_at > datetime.now(UTC),
                Cart.version == Confirmation.cart_version,
                Profile.version == Confirmation.profile_version,
            )
        ).all()
        actions = []
        for _digest, summary, ciphertext, expires_at, address_id, address_version, normal_kind in rows:
            if not ciphertext or _utc(expires_at) <= datetime.now(UTC):
                continue
            address = db.get(Address, address_id)
            if address is None or address.version != address_version or not address.active:
                continue
            high_complete = bool(
                db.scalar(
                    select(ApprovalAction.id).where(
                        ApprovalAction.user_id == principal.user_id,
                        ApprovalAction.confirmation_digest == _digest,
                        ApprovalAction.kind == "high",
                    )
                )
            )
            if normal_kind and (summary.get("total", 0) <= 2000 or high_complete):
                continue
            stage = "high" if summary.get("total", 0) > 2000 and normal_kind else "normal"
            actions.append(
                {
                    "confirmation_id": _open_handle(ciphertext),
                    "stage": stage,
                    "expires_at": _utc(expires_at).isoformat(),
                }
            )
    return {"actions": actions}


def search_restaurants(db: Session, user_id: uuid.UUID, filters: Filters) -> dict[str, Any]:
    profile, allergens, cart = _profile_context(db, user_id)
    effective = effective_constraints(
        profile, allergens, {**cart.active_constraints, "default_override_limit": cart.default_override_limit}, filters
    )
    restaurants = db.scalars(select(Restaurant).order_by(Restaurant.id)).all()
    dishes = db.scalars(select(Dish).order_by(Dish.id)).all()
    als = _allergen_map(db, [dish.id for dish in dishes])
    address = db.get(Address, profile.active_address_id) if profile.active_address_id else None
    results: list[RestaurantView] = []
    for restaurant in restaurants:
        if filters.city and restaurant.city != filters.city:
            continue
        if not filters.city and restaurant.city != profile.city:
            continue
        if filters.cuisine and restaurant.cuisine.lower() != filters.cuisine.lower():
            continue
        if filters.open_only and not restaurant.is_open:
            continue
        if filters.min_rating is not None and float(restaurant.rating) < filters.min_rating:
            continue
        candidates = [
            dish
            for dish in dishes
            if dish.restaurant_id == restaurant.id
            and (
                not filters.query
                or filters.query.lower() in dish.name.lower()
                or filters.query.lower() in restaurant.name.lower()
            )
            and _dish_allowed(dish, als.get(dish.id, []), effective)
        ]
        if filters.max_price is not None:
            candidates = [dish for dish in candidates if dish.price <= filters.max_price]
        if not candidates:
            continue
        eta_values = [eta_minutes(restaurant, address, dish.prep_minutes) for dish in candidates if address]
        eta = min([value for value in eta_values if value is not None], default=None)
        if filters.max_eta_minutes is not None and (eta is None or eta > filters.max_eta_minutes):
            continue
        results.append(
            RestaurantView(
                id=restaurant.id,
                name=restaurant.name,
                city=restaurant.city,
                cuisine=restaurant.cuisine,
                rating=float(restaurant.rating),
                price_band=restaurant.price_band,
                is_open=restaurant.is_open,
                open_hours=restaurant.open_hours,
                min_price=min(dish.price for dish in candidates),
                eta_minutes=eta,
            )
        )
    start, end = filters.offset, filters.offset + filters.limit
    return {
        "items": [item.model_dump() for item in results[start:end]],
        "next_offset": end if end < len(results) else None,
    }


def get_menu(db: Session, user_id: uuid.UUID, restaurant_id: str, filters: Filters) -> dict[str, Any]:
    profile, allergens, cart = _profile_context(db, user_id)
    restaurant = db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise DomainError("NOT_FOUND", "Restaurant not found.", 404)
    if filters.city and restaurant.city != filters.city:
        return {"items": [], "next_offset": None}
    if not filters.city and restaurant.city != profile.city:
        return {"items": [], "next_offset": None}
    if filters.open_only and not restaurant.is_open:
        return {"items": [], "next_offset": None}
    effective = effective_constraints(
        profile, allergens, {**cart.active_constraints, "default_override_limit": cart.default_override_limit}, filters
    )
    dishes = db.scalars(select(Dish).where(Dish.restaurant_id == restaurant_id).order_by(Dish.id)).all()
    als = _allergen_map(db, [dish.id for dish in dishes])
    address = db.get(Address, profile.active_address_id) if profile.active_address_id else None
    output = [
        DishView(
            id=d.id,
            restaurant_id=d.restaurant_id,
            name=d.name,
            veg_type=cast(Any, d.veg_type),
            jain_friendly=d.jain_friendly,
            allergens=als.get(d.id, []),
            spice_level=d.spice_level,
            price=d.price,
            prep_minutes=d.prep_minutes,
            rating=float(d.rating),
            eta_minutes=eta_minutes(restaurant, address, d.prep_minutes) if address else None,
        ).model_dump()
        for d in dishes
        if (not filters.query or filters.query.lower() in d.name.lower())
        and _dish_allowed(d, als.get(d.id, []), effective)
        and (filters.max_price is None or d.price <= filters.max_price)
        and (filters.min_rating is None or float(d.rating) >= filters.min_rating)
        and _eta_allowed(restaurant, address, d.prep_minutes, filters.max_eta_minutes)
    ]
    return {
        "items": output[filters.offset : filters.offset + filters.limit],
        "next_offset": filters.offset + filters.limit if filters.offset + filters.limit < len(output) else None,
    }


def search_dishes(
    db: Session,
    user_id: uuid.UUID,
    quantity: int,
    filters: Filters,
    replacing_dish_id: str | None = None,
    *,
    after_sort_key: tuple[Any, ...] | None = None,
    expected_cart_version: int | None = None,
    expected_profile_version: int | None = None,
    expected_catalogue_revision: str | None = None,
    expected_address_revision: str | None = None,
) -> dict[str, Any]:
    # PostgreSQL's repeatable-read snapshot keeps the revision, user
    # dependencies and ranked catalogue rows from straddling a concurrent
    # catalogue/profile update.  SQLite/unit-test sessions retain their normal
    # transaction semantics.
    if db.get_bind().dialect.name == "postgresql" and not db.in_transaction():
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
    profile, allergens, cart = _profile_context(db, user_id, lock=after_sort_key is not None)
    revision = catalogue_revision(db)
    if expected_cart_version is not None and cart.version != expected_cart_version:
        raise DomainError("CURSOR_STALE", "The search cursor no longer matches this cart.", 409)
    if expected_profile_version is not None and profile.version != expected_profile_version:
        raise DomainError("CURSOR_STALE", "The search cursor no longer matches this profile.", 409)
    if expected_catalogue_revision is not None and revision != expected_catalogue_revision:
        raise DomainError("CURSOR_STALE", "The search cursor no longer matches the catalogue.", 409)
    effective = effective_constraints(
        profile,
        allergens,
        {**cart.active_constraints, "default_override_limit": cart.default_override_limit},
        filters,
    )
    address = db.get(Address, profile.active_address_id) if profile.active_address_id else None
    address_revision = f"{address.id}:{address.version}" if address is not None else ""
    if expected_address_revision is not None and address_revision != expected_address_revision:
        raise DomainError("CURSOR_STALE", "The search cursor no longer matches the delivery address.", 409)
    restaurants = {r.id: r for r in db.scalars(select(Restaurant)).all()}
    all_dishes = db.scalars(select(Dish).order_by(Dish.id)).all()
    als = _allergen_map(db, [dish.id for dish in all_dishes])
    existing = db.scalars(select(CartItem).where(CartItem.cart_id == cart.id)).all()
    current = {item.dish_id: item.quantity for item in existing}
    if replacing_dish_id:
        if replacing_dish_id not in current:
            raise DomainError("INVALID_INPUT", "Replacement requires an existing source line.")
        current.pop(replacing_dish_id, None)
        source = next(item for item in existing if item.dish_id == replacing_dish_id)
    else:
        source = None
    if address is None:
        raise DomainError("ADDRESS_REQUIRED", "An active delivery address is required.")
    candidates: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    for dish in all_dishes:
        restaurant = restaurants.get(dish.restaurant_id)
        if restaurant is None or not restaurant.is_open:
            continue
        if filters.city and restaurant.city != filters.city:
            continue
        if not filters.city and restaurant.city != profile.city:
            continue
        if filters.cuisine and restaurant.cuisine.lower() != filters.cuisine.lower():
            continue
        if (
            filters.query
            and filters.query.lower() not in dish.name.lower()
            and filters.query.lower() not in restaurant.name.lower()
        ):
            continue
        if filters.min_rating is not None and float(dish.rating) < filters.min_rating:
            continue
        if filters.max_price is not None and dish.price > filters.max_price:
            continue
        if source is not None and (dish.id == replacing_dish_id or dish.restaurant_id != source.restaurant_id):
            continue
        dish_als = als.get(dish.id, [])
        if not _dish_allowed(dish, dish_als, effective):
            continue
        if cart.restaurant_id and cart.restaurant_id != dish.restaurant_id:
            continue
        projected = dict(current)
        merged_quantity = projected.get(dish.id, 0) + quantity
        if merged_quantity > MAX_QUANTITY:
            continue
        projected[dish.id] = merged_quantity
        lines = []
        for existing_id, existing_qty in current.items():
            if existing_id == dish.id:
                existing_qty = merged_quantity
            existing_dish = next((item for item in all_dishes if item.id == existing_id), None)
            if existing_dish:
                lines.append((existing_dish, als.get(existing_id, []), existing_qty))
        if dish.id not in current:
            lines.append((dish, dish_als, merged_quantity))
        violations = _violations(lines, restaurant, address, effective)
        if violations:
            continue
        eta_values = [eta_minutes(restaurant, address, row.prep_minutes) for row, _, _ in lines]
        projected_eta = max([value for value in eta_values if value is not None], default=None)
        projected_total = sum(row.price * qty for row, _, qty in lines)
        if filters.max_eta_minutes is not None and (projected_eta is None or projected_eta > filters.max_eta_minutes):
            continue
        # An exact dish first, then dishes named like it, then other dishes of a restaurant
        # that merely has the word in its name ("dosa" also matches "Dosa Express").
        wanted, name = (filters.query or "").lower(), dish.name.lower()
        exact = 0 if wanted and name == wanted else 1 if wanted in name else 2
        candidates.append(
            (
                (
                    exact,
                    -float(dish.rating),
                    projected_eta if projected_eta is not None else 10**9,
                    dish.price,
                    dish.id,
                ),
                {
                    "dish": DishView(
                        id=dish.id,
                        restaurant_id=dish.restaurant_id,
                        name=dish.name,
                        veg_type=cast(Any, dish.veg_type),
                        jain_friendly=dish.jain_friendly,
                        allergens=dish_als,
                        spice_level=dish.spice_level,
                        price=dish.price,
                        prep_minutes=dish.prep_minutes,
                        rating=float(dish.rating),
                        eta_minutes=projected_eta,
                    ).model_dump(),
                    "projected_total": projected_total,
                    "projected_eta_minutes": projected_eta,
                },
            )
        )
    candidates.sort(key=lambda item: item[0])
    if after_sort_key is not None:
        candidates = [candidate for candidate in candidates if candidate[0] > after_sort_key]
        page = candidates[: filters.limit]
    else:
        page = candidates[filters.offset : filters.offset + filters.limit]
    items = [item for _, item in page]
    return {
        "items": items,
        "next_offset": (
            filters.offset + filters.limit
            if after_sort_key is None and filters.offset + filters.limit < len(candidates)
            else None
        ),
        "cart_version": cart.version,
        "profile_version": profile.version,
        "catalogue_revision": revision,
        "address_revision": address_revision,
        "next_sort_key": list(page[-1][0]) if page and len(candidates) > len(page) else None,
    }


def _confirmation_token() -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    return token, _digest(token)


def preview_order(
    db: Session,
    principal: Principal,
    requested: Constraints | None = None,
    expected_version: int | None = None,
    *,
    thread_id: uuid.UUID | str | None = None,
    execution_generation: uuid.UUID | str | None = None,
) -> dict[str, Any]:
    with db.begin():
        assert_atomic_execution_fence(db, principal, thread_id, execution_generation)
        profile, allergens, cart = _profile_context(db, principal.user_id, lock=True)
        if expected_version is not None and cart.version != expected_version:
            raise DomainError("CART_CHANGED", "Cart changed. Reload and retry.", 409)
        effective = effective_constraints(
            profile,
            allergens,
            {**cart.active_constraints, "default_override_limit": cart.default_override_limit},
            requested,
        )
        payload = _cart_payload(db, profile, allergens, cart, constraints=effective)
        if not payload["items"]:
            raise DomainError("EMPTY_CART", "Cart is empty.")
        if payload["violations"]:
            raise DomainError(payload["violations"][0]["code"], "Cart does not satisfy active constraints.")
        address = db.get(Address, cart.address_id or profile.active_address_id)
        restaurant = db.get(Restaurant, cart.restaurant_id)
        if address is None:
            raise DomainError("ADDRESS_REQUIRED", "Select a delivery address.")
        if restaurant is None or not restaurant.is_open:
            raise DomainError("CLOSED", "Restaurant is not accepting orders.", 409)
        payload["address"] = {
            "id": str(address.id),
            "version": address.version,
            "label": address.label,
            "address_text": address.address_text,
            "city": address.city,
            "lat": float(address.lat),
            "lng": float(address.lng),
        }
        token, digest = _confirmation_token()
        db.execute(update_confirmations_revoke(cart.id))
        expires = datetime.now(UTC) + timedelta(minutes=PREVIEW_MINUTES)
        db.add(
            Confirmation(
                id_digest=digest,
                user_id=principal.user_id,
                cart_id=cart.id,
                cart_version=cart.version,
                profile_version=profile.version,
                address_id=address.id,
                address_version=address.version,
                summary=payload,
                handle_ciphertext=_seal_handle(token),
                channel=principal.channel,
                session_binding=str(principal.session_id),
                created_at=utcnow(),
                expires_at=expires,
            )
        )
        return PreviewView(
            confirmation_id=token,
            expires_at=expires.isoformat(),
            cart=CartView.model_validate({key: value for key, value in payload.items() if key != "address"}),
            address_label=address.label,
            requires_extra_confirmation=payload["total"] > 2000,
        ).model_dump()


def update_confirmations_revoke(cart_id: uuid.UUID):
    from sqlalchemy import update

    return (
        update(Confirmation)
        .where(Confirmation.cart_id == cart_id, Confirmation.consumed_at.is_(None), Confirmation.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )


def _load_confirmation(db: Session, user_id: uuid.UUID, token: str) -> Confirmation:
    row = db.scalar(
        select(Confirmation)
        .where(Confirmation.user_id == user_id, Confirmation.id_digest == _digest(token))
        .with_for_update()
    )
    if row is None:
        raise DomainError("NOT_FOUND", "Confirmation not found.", 404)
    now = datetime.now(UTC)
    if row.revoked_at is not None or row.consumed_at is not None:
        raise DomainError("CONFIRMATION_INVALID", "Confirmation is no longer valid.", 409)
    if _utc(row.expires_at) <= now:
        raise DomainError("CONFIRMATION_EXPIRED", "Confirmation expired.", 410)
    return row


def _order_payload(db: Session, order: Order) -> dict[str, Any]:
    items = db.scalars(select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.dish_id)).all()
    events = db.scalars(select(StatusEvent).where(StatusEvent.order_id == order.id).order_by(StatusEvent.seq)).all()
    lines = [
        CartLine(
            dish_id=i.dish_id,
            name=i.snapshot_name,
            quantity=i.quantity,
            unit_price=i.unit_price,
            line_total=i.unit_price * i.quantity,
            veg_type=cast(Any, i.veg_type),
            jain_friendly=i.jain_friendly,
            allergens=i.allergens,
            spice_level=i.spice_level,
        ).model_dump()
        for i in items
    ]
    return {
        "order_id": order.id,
        "restaurant_id": order.restaurant_id,
        "items": lines,
        "total": order.total,
        "currency": "INR",
        "status": order.state,
        "eta_minutes": order.eta_minutes,
        "events": [{"seq": e.seq, "status": e.status, "at": e.occurred_at.isoformat()} for e in events],
    }


def place_order(
    db: Session,
    principal: Principal,
    confirmation_token: str,
    high_value_ack: str | None = None,
    request_id: str | None = None,
    *,
    thread_id: uuid.UUID | str | None = None,
    execution_generation: uuid.UUID | str | None = None,
) -> dict[str, Any]:
    pending_high = False
    ack = None
    with db.begin():
        # Global lock order: profile -> cart -> receipt -> confirmation -> order.
        assert_atomic_execution_fence(
            db,
            principal,
            thread_id,
            execution_generation,
            allow_browser_placement_exemption=True,
        )
        if principal.channel == "genie":
            delegated_preview = db.scalar(
                select(Confirmation).where(
                    Confirmation.user_id == principal.user_id,
                    Confirmation.id_digest == _digest(confirmation_token),
                )
            )
            if delegated_preview is None or delegated_preview.channel != "genie":
                raise DomainError("FORBIDDEN", "Delegated Genie credentials cannot place this preview.", 403)
        profile, allergens, cart = _profile_context(db, principal.user_id, lock=True)
        if request_id:
            digest = _digest(
                _stable_json(
                    {
                        "confirmation_id": confirmation_token,
                        "channel": principal.channel,
                    }
                )
            )
            receipt = db.scalar(
                select(MutationReceipt)
                .where(
                    MutationReceipt.user_id == principal.user_id,
                    MutationReceipt.operation == "place_order",
                    MutationReceipt.request_id == request_id,
                )
                .with_for_update()
            )
            if receipt:
                if receipt.expires_at is not None and _utc(receipt.expires_at) <= datetime.now(UTC):
                    db.delete(receipt)
                    db.flush()
                    receipt = None
                else:
                    if receipt.input_digest != digest:
                        raise DomainError(
                            "REQUEST_ID_CONFLICT", "Request ID was already used with different arguments.", 409
                        )
                    if receipt.result_reference:
                        if high_value_ack is not None:
                            completed_confirmation = db.scalar(
                                select(Confirmation).where(
                                    Confirmation.user_id == principal.user_id,
                                    Confirmation.id_digest == _digest(confirmation_token),
                                )
                            )
                            if (
                                principal.channel == "member"
                                or completed_confirmation is None
                                or not completed_confirmation.high_ack_digest
                                or not secrets.compare_digest(
                                    completed_confirmation.high_ack_digest, _digest(high_value_ack)
                                )
                            ):
                                raise DomainError("ACK_INVALID", "High-value acknowledgment is invalid.", 409)
                        return get_order(db, principal.user_id, uuid.UUID(receipt.result_reference))
            if receipt is None:
                db.add(
                    MutationReceipt(
                        user_id=principal.user_id,
                        operation="place_order",
                        request_id=request_id,
                        input_digest=digest,
                        result_reference="",
                        expires_at=datetime.now(UTC) + timedelta(days=1),
                    )
                )
        confirmation = _load_confirmation(db, principal.user_id, confirmation_token)
        channel_mismatch = confirmation.channel != principal.channel and not (
            principal.channel == "member" and confirmation.channel == "genie"
        )
        session_mismatch = confirmation.session_binding and confirmation.session_binding != str(principal.session_id)
        if channel_mismatch or (
            session_mismatch
            and not (
                confirmation.channel == "genie"
                and principal.channel in {"member", "genie"}
            )
        ):
            raise DomainError("CONFIRMATION_INVALID", "Confirmation is bound to another session.", 409)
        current_address_id = cart.address_id or profile.active_address_id
        if (
            cart.version != confirmation.cart_version
            or profile.version != confirmation.profile_version
            or current_address_id != confirmation.address_id
        ):
            raise DomainError("CART_CHANGED", "Cart changed after preview.", 409)
        address = db.get(Address, confirmation.address_id)
        if address is None or address.version != confirmation.address_version:
            raise DomainError("CART_CHANGED", "Delivery address changed after preview.", 409)
        approved_constraints = Constraints.model_validate(confirmation.summary.get("constraints", {}))
        effective = effective_constraints(
            profile,
            allergens,
            {**cart.active_constraints, "default_override_limit": cart.default_override_limit},
            approved_constraints,
        )
        payload = _cart_payload(db, profile, allergens, cart, constraints=effective)
        payload["address"] = {
            "id": str(address.id),
            "version": address.version,
            "label": address.label,
            "address_text": address.address_text,
            "city": address.city,
            "lat": float(address.lat),
            "lng": float(address.lng),
        }
        if _stable_json(payload) != _stable_json(confirmation.summary):
            raise DomainError("PREVIEW_STALE", "The cart no longer matches the approved preview.", 409)
        if payload["violations"]:
            raise DomainError(payload["violations"][0]["code"], "Cart no longer satisfies constraints.")
        restaurant = db.get(Restaurant, cart.restaurant_id)
        if restaurant is None or not restaurant.is_open:
            raise DomainError("CLOSED", "Restaurant is not accepting orders.", 409)
        if principal.channel == "genie":
            delegated_session = db.get(AuthSession, principal.session_id)
            browser_session_id = delegated_session.parent_session_id if delegated_session else None
            genie_normal_approval = db.scalar(
                select(GenieApproval).where(
                    GenieApproval.user_id == principal.user_id,
                    GenieApproval.confirmation_digest == confirmation.id_digest,
                    GenieApproval.stage == "normal",
                )
            )
            if genie_normal_approval is None or genie_normal_approval.browser_session_id != browser_session_id:
                # Preserve the historical denial code for unapproved delegated
                # credentials while allowing the browser approval route to
                # unlock this exact, version-bound confirmation.
                raise DomainError("FORBIDDEN", "Browser approval is required before Genie placement.", 403)
            if payload["total"] > 2000:
                genie_high_approval = db.scalar(
                    select(GenieApproval).where(
                        GenieApproval.user_id == principal.user_id,
                        GenieApproval.confirmation_digest == confirmation.id_digest,
                        GenieApproval.stage == "high",
                    )
                )
                if genie_high_approval is None:
                    raise DomainError("FORBIDDEN", "A second browser approval is required for this order.", 403)
                if genie_high_approval.browser_session_id != browser_session_id:
                    raise DomainError("FORBIDDEN", "This approval belongs to another browser session.", 403)
        if principal.channel == "member":
            if confirmation.channel == "genie":
                normal_approval_genie = db.scalar(
                    select(GenieApproval).where(
                        GenieApproval.user_id == principal.user_id,
                        GenieApproval.confirmation_digest == confirmation.id_digest,
                        GenieApproval.stage == "normal",
                        GenieApproval.browser_session_id == principal.session_id,
                    )
                )
            else:
                normal_approval_member = db.scalar(
                    select(ApprovalAction).where(
                        ApprovalAction.user_id == principal.user_id,
                        ApprovalAction.confirmation_digest == confirmation.id_digest,
                        ApprovalAction.kind == "normal",
                    )
                )
            if confirmation.channel == "genie":
                normal_present = normal_approval_genie is not None
            else:
                normal_present = normal_approval_member is not None
            if not normal_present:
                raise DomainError("APPROVAL_REQUIRED", "Browser approval is required before placement.", 409)
            if payload["total"] > 2000:
                if confirmation.channel == "genie":
                    high_approval_genie = db.scalar(
                        select(GenieApproval).where(
                            GenieApproval.user_id == principal.user_id,
                            GenieApproval.confirmation_digest == confirmation.id_digest,
                            GenieApproval.stage == "high",
                            GenieApproval.browser_session_id == principal.session_id,
                        )
                    )
                else:
                    high_approval_member = db.scalar(
                        select(ApprovalAction).where(
                            ApprovalAction.user_id == principal.user_id,
                            ApprovalAction.confirmation_digest == confirmation.id_digest,
                            ApprovalAction.kind == "high",
                        )
                    )
                if confirmation.channel == "genie":
                    high_present = high_approval_genie is not None
                else:
                    high_present = high_approval_member is not None
                if not high_present:
                    raise DomainError("HIGH_VALUE_CONFIRMATION_REQUIRED", "A second browser approval is required.", 409)
        # The acknowledgement handshake is only for external bearer clients. Genie
        # reached this line with both browser approvals verified above, which is
        # the stronger control, and has no way to carry an acknowledgement.
        if principal.channel not in {"member", "genie"} and payload["total"] > 2000:
            if not confirmation.high_ack_digest:
                ack, digest = _confirmation_token()
                confirmation.high_ack_digest = digest
                confirmation.high_ack_ciphertext = _seal_handle(ack)
                pending_high = True
            elif high_value_ack is None:
                if not confirmation.high_ack_ciphertext or _utc(confirmation.expires_at) <= datetime.now(UTC):
                    raise DomainError("ACK_INVALID", "High-value acknowledgment is unavailable.", 409)
                ack = _open_handle(confirmation.high_ack_ciphertext)
                pending_high = True
            elif not secrets.compare_digest(confirmation.high_ack_digest, _digest(high_value_ack)):
                raise DomainError("ACK_INVALID", "High-value acknowledgment is invalid.", 409)
        elif high_value_ack is not None:
            raise DomainError("ACK_INVALID", "High-value acknowledgment is not applicable.", 409)
        if pending_high:
            pass
        else:
            cart_items = db.scalars(select(CartItem).where(CartItem.cart_id == cart.id)).all()
            cart_dish_rows = db.scalars(select(Dish).where(Dish.id.in_([item.dish_id for item in cart_items]))).all()
            prep_snapshot = max((dish.prep_minutes for dish in cart_dish_rows), default=0)
            travel_snapshot = max(0, (payload["eta_minutes"] or 0) - prep_snapshot)
            placed_at = utcnow()
            accepted_offset = max(1, min(30, math.ceil(prep_snapshot / 3)))
            order = Order(
                user_id=principal.user_id,
                confirmation_digest=confirmation.id_digest,
                restaurant_id=restaurant.id,
                address_snapshot={
                    "id": str(confirmation.address_id),
                    "version": address.version,
                    "label": address.label,
                    "address_text": address.address_text,
                    "city": address.city,
                    "lat": float(address.lat),
                    "lng": float(address.lng),
                },
                total=payload["total"],
                eta_minutes=payload["eta_minutes"] or 0,
                prep_minutes_snapshot=prep_snapshot,
                travel_minutes_snapshot=travel_snapshot,
                state="PLACED",
                state_version=1,
                next_transition_at=placed_at + timedelta(minutes=accepted_offset),
                placed_at=placed_at,
            )
            db.add(order)
            db.flush()
            dishes = {item.dish_id: item for item in cart_items}
            dish_rows = {d.id: d for d in db.scalars(select(Dish).where(Dish.id.in_(list(dishes)))).all()}
            als = _allergen_map(db, list(dishes))
            for dish_id, item in dishes.items():
                d = dish_rows[dish_id]
                db.add(
                    OrderItem(
                        order_id=order.id,
                        dish_id=d.id,
                        snapshot_name=d.name,
                        veg_type=d.veg_type,
                        jain_friendly=d.jain_friendly,
                        allergens=als.get(d.id, []),
                        spice_level=d.spice_level,
                        unit_price=d.price,
                        quantity=item.quantity,
                    )
                )
            db.add(StatusEvent(order_id=order.id, seq=1, status="PLACED", occurred_at=utcnow()))
            confirmation.consumed_at = utcnow()
            db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
            cart.restaurant_id = None
            cart.active_constraints = {}
            cart.default_override_limit = None
            cart.version += 1
            if request_id:
                receipt = db.scalar(
                    select(MutationReceipt).where(
                        MutationReceipt.user_id == principal.user_id,
                        MutationReceipt.operation == "place_order",
                        MutationReceipt.request_id == request_id,
                    )
                )
                if receipt:
                    receipt.result_reference = str(order.id)
    if pending_high:
        raise DomainError(
            "HIGH_VALUE_CONFIRMATION_REQUIRED",
            "A second approval is required for this order.",
            409,
            {"high_value_ack": ack},
        )
    return _order_payload(db, order)


def get_order(db: Session, user_id: uuid.UUID, order_id: uuid.UUID) -> dict[str, Any]:
    order = db.scalar(select(Order).where(Order.id == order_id, Order.user_id == user_id))
    if order is None:
        raise DomainError("NOT_FOUND", "Order not found.", 404)
    return _order_payload(db, order)


def list_orders(db: Session, user_id: uuid.UUID, limit: int = 25, offset: int = 0) -> dict[str, Any]:
    orders = db.scalars(
        select(Order)
        .where(Order.user_id == user_id)
        .order_by(Order.placed_at.desc(), Order.id)
        .offset(offset)
        .limit(limit + 1)
    ).all()
    return {
        "items": [_order_payload(db, order) for order in orders[:limit]],
        "next_offset": offset + limit if len(orders) > limit else None,
    }


def cancel_order(db: Session, user_id: uuid.UUID, order_id: uuid.UUID) -> dict[str, Any]:
    with db.begin():
        order = db.scalar(select(Order).where(Order.id == order_id, Order.user_id == user_id).with_for_update())
        if order is None:
            raise DomainError("NOT_FOUND", "Order not found.", 404)
        if order.state == "CANCELLED":
            return _order_payload(db, order)
        if order.state not in {"PLACED", "ACCEPTED"}:
            raise DomainError("STATE_CONFLICT", "Order can no longer be cancelled.", 409)
        order.state = "CANCELLED"
        order.state_version += 1
        order.next_transition_at = None
        seq = (
            db.scalar(
                select(StatusEvent.seq)
                .where(StatusEvent.order_id == order.id)
                .order_by(StatusEvent.seq.desc())
                .limit(1)
            )
            or 0
        )
        db.add(StatusEvent(order_id=order.id, seq=seq + 1, status="CANCELLED", occurred_at=utcnow()))
        return _order_payload(db, order)


def track_order(
    db: Session, user_id: uuid.UUID, order_id: uuid.UUID | None = None, confirmation_token: str | None = None
) -> dict[str, Any]:
    if order_id:
        return get_order(db, user_id, order_id)
    if confirmation_token:
        row = db.scalar(
            select(Confirmation).where(
                Confirmation.user_id == user_id, Confirmation.id_digest == _digest(confirmation_token)
            )
        )
        if row:
            order = db.scalar(select(Order).where(Order.user_id == user_id, Order.confirmation_digest == row.id_digest))
            if order:
                return _order_payload(db, order)
    raise DomainError("NOT_FOUND", "Order not found.", 404)
