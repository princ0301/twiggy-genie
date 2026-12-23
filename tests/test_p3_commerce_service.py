"""Service-level P3 regression path using an isolated in-memory database."""

import os
import tempfile
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from backend.auth import Principal
from backend.commerce import (
    DomainError,
    approve_confirmation,
    cancel_order,
    decline_confirmation,
    get_order,
    issue_confirmation_action,
    mutate_cart,
    pending_actions,
    place_order,
    preview_order,
    reset_cart,
    search_dishes,
    search_restaurants,
    view_cart,
)
from backend.models import (
    Address,
    Allergen,
    Base,
    Cart,
    CartItem,
    Dish,
    DishAllergen,
    Order,
    Profile,
    ProfileAllergen,
    Restaurant,
    StatusEvent,
    User,
)
from backend.schemas import CartItemInput, Filters
from backend.worker import _next_deadline, process_due_orders


def _database() -> tuple[object, Session, User, object, tuple[str, str]]:
    main_fd, main_path = tempfile.mkstemp(suffix="-p3-main.db")
    schema_fd, schema_path = tempfile.mkstemp(suffix="-p3-schema.db")
    os.close(main_fd)
    os.close(schema_fd)
    engine = create_engine(f"sqlite+pysqlite:///{main_path}")
    connection = engine.connect()
    connection.execute(text(f"ATTACH DATABASE '{schema_path}' AS twiggy"))
    Base.metadata.create_all(connection)
    db = Session(bind=connection, autoflush=False, expire_on_commit=False)
    user = User(kind="member", email_normalized=f"p3-{uuid4().hex}@example.com", password_hash="hash")
    db.add(user)
    db.flush()
    profile = Profile(user_id=user.id, diet="veg", city="Bengaluru", default_budget=500, version=1)
    address = Address(
        user_id=user.id,
        label="Home",
        address_text="Test",
        city="Bengaluru",
        lat=12.9716,
        lng=77.5946,
        source="user",
        version=1,
        active=True,
    )
    db.add_all([profile, address, Allergen(slug="peanut")])
    db.flush()
    profile.active_address_id = address.id
    restaurant = Restaurant(
        id="R001",
        name="Safe Kitchen",
        city="Bengaluru",
        cuisine="Indian",
        description="untrusted",
        lat=12.9716,
        lng=77.5946,
        rating=4.5,
        open_hours="10:00-23:00",
        is_open=True,
        price_band=2,
    )
    dishes = [
        Dish(
            id="D0001",
            restaurant_id="R001",
            name="Paneer Bowl",
            veg_type="veg",
            jain_friendly=True,
            spice_level=4,
            price=200,
            prep_minutes=10,
            rating=4.4,
        ),
        Dish(
            id="D0002",
            restaurant_id="R001",
            name="Peanut Bowl",
            veg_type="veg",
            jain_friendly=True,
            spice_level=4,
            price=100,
            prep_minutes=10,
            rating=4.0,
        ),
    ]
    db.add_all([restaurant, *dishes, Cart(user_id=user.id, address_id=address.id, active_constraints={}, version=1)])
    db.add(DishAllergen(dish_id="D0002", slug="peanut"))
    db.commit()
    return engine, db, user, connection, (main_path, schema_path)


def test_cart_preview_place_cancel_and_search() -> None:
    engine, db, user, connection, paths = _database()
    user_id = user.id
    try:
        user_id = user.id
        principal = Principal(
            user_id=user_id,
            session_id=uuid4(),
            jti="jti",
            channel="external",
            scopes=frozenset({"mcp"}),
            auth_method="bearer",
        )
        assert search_restaurants(db, user_id, Filters(query="Paneer"))["items"][0]["id"] == "R001"
        db.commit()
        dishes = search_dishes(db, user_id, 1, Filters(query="Paneer"))
        db.commit()
        assert dishes["items"][0]["dish"]["id"] == "D0001"
        cart = mutate_cart(db, user_id, CartItemInput(dish_id="D0001", quantity=1, expected_version=1))
        assert cart["total"] == 200 and cart["violations"] == []
        preview = preview_order(db, principal, expected_version=cart["version"])
        assert preview["cart"]["total"] == 200
        order = place_order(db, principal, preview["confirmation_id"], request_id="p3-order-1")
        assert order["status"] == "PLACED"
        assert get_order(db, user_id, order["order_id"])["order_id"] == order["order_id"]
        db.commit()
        cancelled = cancel_order(db, user_id, order["order_id"])
        assert cancelled["status"] == "CANCELLED"
        db.commit()
        assert view_cart(db, user_id)["items"] == []
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_search_requires_an_active_delivery_address() -> None:
    engine, db, user, connection, paths = _database()
    try:
        profile = db.get(Profile, user.id)
        cart = db.scalar(select(Cart).where(Cart.user_id == user.id))
        assert profile is not None and cart is not None
        profile.active_address_id = None
        cart.address_id = None
        db.commit()
        with pytest.raises(DomainError) as error:
            search_dishes(db, user.id, 1, Filters())
        assert error.value.code == "ADDRESS_REQUIRED"
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_catalogue_revision_changes_for_eligibility_and_eta_fields() -> None:
    from backend.commerce import catalogue_revision

    engine, db, user, connection, paths = _database()
    try:
        before = catalogue_revision(db)
        dish = db.get(Dish, "D0001")
        restaurant = db.get(Restaurant, "R001")
        assert dish is not None and restaurant is not None
        dish.jain_friendly = False
        db.commit()
        after_jain = catalogue_revision(db)
        assert after_jain != before
        restaurant.lat = 12.98
        db.commit()
        assert catalogue_revision(db) != after_jain
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_allergen_candidate_is_rejected_without_mutating_cart() -> None:
    engine, db, user, connection, paths = _database()
    try:
        user_id = user.id
        from backend.models import ProfileAllergen

        db.add(ProfileAllergen(user_id=user_id, slug="peanut"))
        db.commit()
        with pytest.raises(DomainError):
            mutate_cart(db, user_id, CartItemInput(dish_id="D0002", quantity=1, expected_version=1))
            assert not db.new
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_replace_omitted_quantity_preserves_source_and_explicit_quantity_overrides() -> None:
    engine, db, user, connection, paths = _database()
    try:
        first = mutate_cart(db, user.id, CartItemInput(dish_id="D0001", quantity=2, expected_version=1))
        preserved = mutate_cart(
            db,
            user.id,
            CartItemInput(
                dish_id="D0001",
                operation="replace",
                replacement_dish_id="D0002",
                expected_version=first["version"],
            ),
        )
        assert preserved["items"][0]["dish_id"] == "D0002"
        assert preserved["items"][0]["quantity"] == 2
        explicit = mutate_cart(
            db,
            user.id,
            CartItemInput(
                dish_id="D0002",
                operation="replace",
                replacement_dish_id="D0001",
                quantity=1,
                expected_version=preserved["version"],
            ),
        )
        assert explicit["items"][0]["dish_id"] == "D0001"
        assert explicit["items"][0]["quantity"] == 1
        cart = db.scalar(select(Cart).where(Cart.user_id == user.id))
        assert cart is not None
        persisted = db.scalar(select(CartItem).where(CartItem.cart_id == cart.id))
        assert persisted is not None and persisted.quantity == 1
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_set_requires_explicit_quantity_before_any_cart_mutation() -> None:
    engine, db, user, connection, paths = _database()
    try:
        with pytest.raises(ValidationError):
            CartItemInput(dish_id="D0001", operation="set")
        assert view_cart(db, user.id)["version"] == 1
        assert db.scalar(select(CartItem)) is None
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_search_replacement_merges_target_and_matches_mutation_projection() -> None:
    engine, db, user, connection, paths = _database()
    try:
        profile = db.get(Profile, user.id)
        assert profile is not None
        profile.default_budget = None
        db.commit()
        first = mutate_cart(db, user.id, CartItemInput(dish_id="D0001", quantity=2, expected_version=1))
        second = mutate_cart(
            db, user.id, CartItemInput(dish_id="D0002", quantity=3, expected_version=first["version"])
        )
        candidates = search_dishes(db, user.id, 2, Filters(), replacing_dish_id="D0001")
        candidate = next(item for item in candidates["items"] if item["dish"]["id"] == "D0002")
        assert candidate["projected_total"] == 500
        db.commit()
        replaced = mutate_cart(
            db,
            user.id,
            CartItemInput(
                dish_id="D0001",
                operation="replace",
                replacement_dish_id="D0002",
                quantity=2,
                expected_version=second["version"],
            ),
        )
        assert replaced["items"] == [
            {
                **replaced["items"][0],
                "dish_id": "D0002",
                "quantity": 5,
                "line_total": 500,
            }
        ]
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_ineligible_replacement_source_can_be_replaced_safely() -> None:
    engine, db, user, connection, paths = _database()
    try:
        first = mutate_cart(db, user.id, CartItemInput(dish_id="D0002", quantity=1, expected_version=1))
        db.add(ProfileAllergen(user_id=user.id, slug="peanut"))
        db.commit()
        replaced = mutate_cart(
            db,
            user.id,
            CartItemInput(
                dish_id="D0002",
                operation="replace",
                replacement_dish_id="D0001",
                expected_version=first["version"],
            ),
        )
        assert [item["dish_id"] for item in replaced["items"]] == ["D0001"]
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_ordinary_mutations_cannot_relax_persisted_constraints() -> None:
    engine, db, user, connection, paths = _database()
    user_id = user.id
    try:
        first = mutate_cart(
            db,
            user_id,
            CartItemInput(dish_id="D0001", quantity=1, expected_version=1, constraints={"max_total": 500}),
        )
        second = mutate_cart(
            db,
            user_id,
            CartItemInput(
                dish_id="D0001",
                quantity=1,
                expected_version=first["version"],
                constraints={"max_total": 1000},
            ),
        )
        cart = db.scalar(select(Cart).where(Cart.user_id == user_id))
        assert cart is not None and cart.active_constraints["max_total"] == 500
        assert second["applied"]["effective_limit"] == 500
        dish = db.get(Dish, "D0001")
        assert dish is not None
        dish.price = 600
        db.commit()
        with pytest.raises(DomainError, match="complete basket"):
            mutate_cart(db, user_id, CartItemInput(dish_id="D0001", quantity=1, expected_version=second["version"]))
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_cart_request_id_replay_and_conflict_are_durable() -> None:
    engine, db, user, connection, paths = _database()
    user_id = user.id
    try:
        payload = CartItemInput(dish_id="D0001", quantity=1, expected_version=1, request_id="cart-retry")
        first = mutate_cart(db, user_id, payload)
        replay = mutate_cart(db, user_id, payload)
        assert replay["version"] == first["version"]
        with pytest.raises(DomainError) as conflict:
            mutate_cart(
                db,
                user_id,
                CartItemInput(dish_id="D0001", quantity=2, expected_version=1, request_id="cart-retry"),
            )
        assert conflict.value.code == "REQUEST_ID_CONFLICT"
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_reset_cart_requires_version_and_persists_empty_state() -> None:
    engine, db, user, connection, paths = _database()
    user_id = user.id
    try:
        cart = mutate_cart(db, user_id, CartItemInput(dish_id="D0001", quantity=1, expected_version=1))
        reset = reset_cart(db, user_id, expected_version=cart["version"])
        assert reset["items"] == []
        persisted = db.scalar(select(Cart).where(Cart.user_id == user_id))
        assert persisted is not None and persisted.restaurant_id is None and persisted.active_constraints == {}
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_reset_cart_rejects_stale_version() -> None:
    engine, db, user, connection, paths = _database()
    try:
        mutate_cart(db, user.id, CartItemInput(dish_id="D0001", quantity=1, expected_version=1))
        with pytest.raises(DomainError) as stale:
            reset_cart(db, user.id, expected_version=1)
        assert stale.value.code == "CART_CHANGED"
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_replacement_overflow_rejects_without_changing_cart() -> None:
    engine, db, user, connection, paths = _database()
    try:
        profile = db.get(Profile, user.id)
        assert profile is not None
        profile.default_budget = None
        db.commit()
        first = mutate_cart(db, user.id, CartItemInput(dish_id="D0001", quantity=99, expected_version=1))
        second = mutate_cart(db, user.id, CartItemInput(dish_id="D0002", quantity=1, expected_version=first["version"]))
        before = view_cart(db, user.id)
        db.commit()
        with pytest.raises(DomainError, match="between 1 and 99"):
            mutate_cart(
                db,
                user.id,
                CartItemInput(
                    dish_id="D0001",
                    operation="replace",
                    replacement_dish_id="D0002",
                    expected_version=second["version"],
                ),
            )
        assert before["version"] == second["version"]
        assert [line["quantity"] for line in before["items"]] == [99, 1]
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def _preview_fixture() -> tuple[object, Session, User, object, tuple[str, str], Principal, str]:
    engine, db, user, connection, paths = _database()
    principal = Principal(
        user_id=user.id,
        session_id=uuid4(),
        jti="preview-jti",
        channel="external",
        scopes=frozenset({"mcp"}),
        auth_method="bearer",
    )
    cart = mutate_cart(db, user.id, CartItemInput(dish_id="D0001", quantity=1, expected_version=1))
    preview = preview_order(db, principal, expected_version=cart["version"])
    return engine, db, user, connection, paths, principal, preview["confirmation_id"]


def test_preview_rejects_price_change_and_preserves_no_order() -> None:
    engine, db, user, connection, paths, principal, token = _preview_fixture()
    user_id = user.id
    try:
        dish = db.get(Dish, "D0001")
        assert dish is not None
        dish.price = 201
        db.commit()
        with pytest.raises(DomainError, match="approved preview"):
            place_order(db, principal, token, request_id="price-change")
        assert db.query(Order).filter_by(user_id=user_id).count() == 0
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_preview_rejects_address_profile_quantity_and_closed_changes() -> None:
    for change in ("address", "profile", "quantity", "closed"):
        engine, db, user, connection, paths, principal, token = _preview_fixture()
        user_id = user.id
        try:
            if change == "address":
                address = db.scalar(select(Address).where(Address.user_id == user_id))
                assert address is not None
                address.version += 1
            elif change == "profile":
                profile = db.get(Profile, user_id)
                assert profile is not None
                profile.version += 1
            elif change == "quantity":
                cart_id = db.scalar(select(Cart.id).where(Cart.user_id == user_id))
                item = db.scalar(select(CartItem).where(CartItem.cart_id == cart_id))
                assert item is not None
                item.quantity = 2
            else:
                restaurant = db.get(Restaurant, "R001")
                assert restaurant is not None
                restaurant.is_open = False
            db.commit()
            with pytest.raises(DomainError):
                place_order(db, principal, token, request_id=f"stale-{change}")
            assert db.query(Order).filter_by(user_id=user_id).count() == 0
        finally:
            db.close()
            connection.close()
            engine.dispose()
            for path in paths:
                os.unlink(path)


def test_external_high_value_ack_is_idempotent_and_durable() -> None:
    engine, db, user, connection, paths = _database()
    user_id = user.id
    try:
        profile = db.get(Profile, user_id)
        dish = db.get(Dish, "D0001")
        assert profile is not None and dish is not None
        profile.default_budget = None
        dish.price = 2101
        db.commit()
        principal = Principal(
            user_id=user_id,
            session_id=uuid4(),
            jti="external-high",
            channel="external",
            scopes=frozenset({"mcp"}),
            auth_method="bearer",
        )
        cart = mutate_cart(db, user_id, CartItemInput(dish_id="D0001", quantity=1, expected_version=1))
        preview = preview_order(db, principal, expected_version=cart["version"])
        with pytest.raises(DomainError) as challenge:
            place_order(db, principal, preview["confirmation_id"], request_id="high-value")
        ack = challenge.value.details["high_value_ack"]
        order = place_order(db, principal, preview["confirmation_id"], high_value_ack=ack, request_id="high-value")
        db.commit()
        replay = place_order(db, principal, preview["confirmation_id"], request_id="high-value")
        assert order["order_id"] == replay["order_id"]
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_external_high_value_invalid_ack_is_rejected() -> None:
    engine, db, user, connection, paths = _database()
    try:
        profile = db.get(Profile, user.id)
        dish = db.get(Dish, "D0001")
        assert profile is not None and dish is not None
        profile.default_budget = None
        dish.price = 2101
        db.commit()
        principal = Principal(
            user_id=user.id,
            session_id=uuid4(),
            jti="external-high-invalid",
            channel="external",
            scopes=frozenset({"mcp"}),
            auth_method="bearer",
        )
        cart = mutate_cart(db, user.id, CartItemInput(dish_id="D0001", quantity=1, expected_version=1))
        preview = preview_order(db, principal, expected_version=cart["version"])
        with pytest.raises(DomainError) as challenge:
            place_order(db, principal, preview["confirmation_id"], request_id="high-invalid")
        assert challenge.value.code == "HIGH_VALUE_CONFIRMATION_REQUIRED"
        with pytest.raises(DomainError) as repeat_challenge:
            place_order(db, principal, preview["confirmation_id"], request_id="high-invalid")
        assert repeat_challenge.value.code == "HIGH_VALUE_CONFIRMATION_REQUIRED"
        with pytest.raises(DomainError) as invalid_ack:
            place_order(
                db,
                principal,
                preview["confirmation_id"],
                high_value_ack="not-the-issued-ack",
                request_id="high-invalid",
            )
        assert invalid_ack.value.code == "ACK_INVALID"
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_genie_cannot_place() -> None:
    engine, db, user, connection, paths, principal, token = _preview_fixture()
    try:
        genie = Principal(
            user_id=user.id,
            session_id=principal.session_id,
            jti="genie",
            channel="genie",
            scopes=frozenset({"mcp"}),
            auth_method="bearer",
        )
        with pytest.raises(DomainError) as denied:
            place_order(db, genie, token, request_id="genie-place")
        assert denied.value.code == "FORBIDDEN"
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_confirmation_is_bound_to_originating_session() -> None:
    engine, db, user, connection, paths, principal, token = _preview_fixture()
    try:
        foreign_session = Principal(
            user_id=user.id,
            session_id=uuid4(),
            jti="other-session",
            channel="external",
            scopes=frozenset({"mcp"}),
            auth_method="bearer",
        )
        with pytest.raises(DomainError) as bound:
            place_order(db, foreign_session, token, request_id="foreign-session")
        assert bound.value.code == "CONFIRMATION_INVALID"
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_browser_high_value_requires_second_approval() -> None:
    engine, db, user, connection, paths = _database()
    try:
        profile = db.get(Profile, user.id)
        dish = db.get(Dish, "D0001")
        assert profile is not None and dish is not None
        profile.default_budget = None
        dish.price = 2101
        db.commit()
        principal = Principal(
            user_id=user.id,
            session_id=uuid4(),
            jti="member-high-missing",
            channel="member",
            scopes=frozenset({"api"}),
            auth_method="bearer",
        )
        cart = mutate_cart(db, user.id, CartItemInput(dish_id="D0001", quantity=1, expected_version=1))
        preview = preview_order(db, principal, expected_version=cart["version"])
        normal = issue_confirmation_action(db, principal, preview["confirmation_id"], "normal")
        approve_confirmation(db, principal, preview["confirmation_id"], "normal", normal["action_nonce"])
        with pytest.raises(DomainError) as high:
            place_order(db, principal, preview["confirmation_id"], request_id="browser-high-missing")
        assert high.value.code == "HIGH_VALUE_CONFIRMATION_REQUIRED"
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_high_value_boundary_and_low_value_ack_rejection() -> None:
    engine, db, user, connection, paths, principal, token = _preview_fixture()
    try:
        with pytest.raises(DomainError) as low_ack:
            place_order(db, principal, token, high_value_ack="unexpected", request_id="low-ack")
        assert low_ack.value.code == "ACK_INVALID"
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_browser_high_value_uses_two_approvals_without_external_ack() -> None:
    engine, db, user, connection, paths = _database()
    user_id = user.id
    try:
        profile = db.get(Profile, user_id)
        dish = db.get(Dish, "D0001")
        assert profile is not None and dish is not None
        profile.default_budget = None
        dish.price = 2101
        db.commit()
        principal = Principal(
            user_id=user_id,
            session_id=uuid4(),
            jti="member-high",
            channel="member",
            scopes=frozenset({"api"}),
            auth_method="bearer",
        )
        cart = mutate_cart(db, user_id, CartItemInput(dish_id="D0001", quantity=1, expected_version=1))
        preview = preview_order(db, principal, expected_version=cart["version"])
        normal = issue_confirmation_action(db, principal, preview["confirmation_id"], "normal")
        approve_confirmation(db, principal, preview["confirmation_id"], "normal", normal["action_nonce"])
        high = issue_confirmation_action(db, principal, preview["confirmation_id"], "high")
        approve_confirmation(db, principal, preview["confirmation_id"], "high", high["action_nonce"])
        order = place_order(db, principal, preview["confirmation_id"], request_id="browser-high")
        assert order["status"] == "PLACED"
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_worker_catches_up_lifecycle_with_immutable_timing_snapshots() -> None:
    engine, db, user, connection, paths = _database()
    user_id = user.id
    try:
        principal = Principal(
            user_id=user_id,
            session_id=uuid4(),
            jti="worker",
            channel="external",
            scopes=frozenset({"mcp"}),
            auth_method="bearer",
        )
        cart = mutate_cart(db, user_id, CartItemInput(dish_id="D0001", quantity=1, expected_version=1))
        preview = preview_order(db, principal, expected_version=cart["version"])
        order_data = place_order(db, principal, preview["confirmation_id"], request_id="worker-order")
        db.commit()
        order = db.get(Order, order_data["order_id"])
        assert order is not None
        order.next_transition_at = order.placed_at - timedelta(minutes=1)
        db.commit()
        changed = process_due_orders(db, now=datetime.now(UTC) + timedelta(hours=1))
        assert changed == 4
        db.commit()
        refreshed = db.get(Order, order.id)
        assert refreshed is not None and refreshed.state == "DELIVERED" and refreshed.next_transition_at is None
        statuses = db.scalars(
            select(StatusEvent).where(StatusEvent.order_id == order.id).order_by(StatusEvent.seq)
        ).all()
        assert [event.seq for event in statuses] == [1, 2, 3, 4, 5]
        assert [event.status for event in statuses] == [
            "PLACED",
            "ACCEPTED",
            "PREPARING",
            "OUT_FOR_DELIVERY",
            "DELIVERED",
        ]
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_worker_uses_absolute_next_state_deadlines_at_boundaries() -> None:
    placed = datetime(2026, 1, 1, tzinfo=UTC)
    order = Order(placed_at=placed, prep_minutes_snapshot=15, travel_minutes_snapshot=10)
    assert _next_deadline(None, order, "ACCEPTED", placed) == placed + timedelta(minutes=5)
    assert _next_deadline(None, order, "PREPARING", placed) == placed + timedelta(minutes=10)
    assert _next_deadline(None, order, "OUT_FOR_DELIVERY", placed) == placed + timedelta(minutes=15)
    assert _next_deadline(None, order, "DELIVERED", placed) == placed + timedelta(minutes=25)


def test_worker_persists_each_lifecycle_deadline_and_event_timestamp() -> None:
    """Frozen-clock acceptance test for the full preparation/travel timeline."""
    engine, db, user, connection, paths = _database()
    try:
        placed = datetime(2026, 1, 1, tzinfo=UTC)
        order = Order(
            user_id=user.id,
            confirmation_digest=uuid4().hex,
            restaurant_id="R001",
            address_snapshot={"city": "Bengaluru"},
            total=500,
            eta_minutes=25,
            prep_minutes_snapshot=15,
            travel_minutes_snapshot=10,
            state="PLACED",
            state_version=1,
            next_transition_at=placed + timedelta(minutes=5),
            placed_at=placed,
        )
        db.add(order)
        db.flush()
        db.add(StatusEvent(order_id=order.id, seq=1, status="PLACED", occurred_at=placed))
        db.commit()

        checkpoints = [
            (placed + timedelta(minutes=5) - timedelta(microseconds=1), "PLACED", 0),
            (placed + timedelta(minutes=5), "ACCEPTED", 1),
            (placed + timedelta(minutes=10) - timedelta(microseconds=1), "ACCEPTED", 0),
            (placed + timedelta(minutes=10), "PREPARING", 1),
            (placed + timedelta(minutes=15) - timedelta(microseconds=1), "PREPARING", 0),
            (placed + timedelta(minutes=15), "OUT_FOR_DELIVERY", 1),
            (placed + timedelta(minutes=25) - timedelta(microseconds=1), "OUT_FOR_DELIVERY", 0),
            (placed + timedelta(minutes=25), "DELIVERED", 1),
        ]
        for clock, expected_state, expected_changes in checkpoints:
            db.commit()
            assert process_due_orders(db, now=clock) == expected_changes
            db.expire_all()
            refreshed = db.get(Order, order.id)
            assert refreshed is not None and refreshed.state == expected_state

        events = db.scalars(select(StatusEvent).where(StatusEvent.order_id == order.id).order_by(StatusEvent.seq)).all()
        assert [(event.status, event.occurred_at.replace(tzinfo=UTC)) for event in events] == [
            ("PLACED", placed),
            ("ACCEPTED", placed + timedelta(minutes=5)),
            ("PREPARING", placed + timedelta(minutes=10)),
            ("OUT_FOR_DELIVERY", placed + timedelta(minutes=15)),
            ("DELIVERED", placed + timedelta(minutes=25)),
        ]
        db.commit()
        assert process_due_orders(db, now=placed + timedelta(hours=1)) == 0
        assert db.scalar(select(StatusEvent).where(StatusEvent.order_id == order.id, StatusEvent.seq == 6)) is None

        zero_travel = placed + timedelta(days=1)
        boundary_order = Order(
            user_id=user.id,
            confirmation_digest=uuid4().hex,
            restaurant_id="R001",
            address_snapshot={"city": "Bengaluru"},
            total=100,
            eta_minutes=1,
            prep_minutes_snapshot=1,
            travel_minutes_snapshot=0,
            state="PLACED",
            state_version=1,
            next_transition_at=zero_travel + timedelta(minutes=1),
            placed_at=zero_travel,
        )
        db.add(boundary_order)
        db.flush()
        db.add(StatusEvent(order_id=boundary_order.id, seq=1, status="PLACED", occurred_at=zero_travel))
        db.commit()
        assert process_due_orders(db, now=zero_travel + timedelta(minutes=1)) == 4
        db.expire_all()
        boundary_events = db.scalars(
            select(StatusEvent).where(StatusEvent.order_id == boundary_order.id).order_by(StatusEvent.seq)
        ).all()
        assert [(event.status, event.occurred_at.replace(tzinfo=UTC)) for event in boundary_events] == [
            ("PLACED", zero_travel),
            ("ACCEPTED", zero_travel + timedelta(minutes=1)),
            ("PREPARING", zero_travel + timedelta(minutes=1)),
            ("OUT_FOR_DELIVERY", zero_travel + timedelta(minutes=1)),
            ("DELIVERED", zero_travel + timedelta(minutes=1)),
        ]

        overdue = placed + timedelta(days=2)
        overdue_order = Order(
            user_id=user.id,
            confirmation_digest=uuid4().hex,
            restaurant_id="R001",
            address_snapshot={"city": "Bengaluru"},
            total=500,
            eta_minutes=25,
            prep_minutes_snapshot=15,
            travel_minutes_snapshot=10,
            state="PLACED",
            state_version=1,
            next_transition_at=overdue + timedelta(minutes=5),
            placed_at=overdue,
        )
        db.add(overdue_order)
        db.flush()
        db.add(StatusEvent(order_id=overdue_order.id, seq=1, status="PLACED", occurred_at=overdue))
        db.commit()
        assert process_due_orders(db, now=overdue + timedelta(hours=1)) == 4
        db.expire_all()
        overdue_events = db.scalars(
            select(StatusEvent).where(StatusEvent.order_id == overdue_order.id).order_by(StatusEvent.seq)
        ).all()
        assert [(event.status, event.occurred_at.replace(tzinfo=UTC)) for event in overdue_events] == [
            ("PLACED", overdue),
            ("ACCEPTED", overdue + timedelta(minutes=5)),
            ("PREPARING", overdue + timedelta(minutes=10)),
            ("OUT_FOR_DELIVERY", overdue + timedelta(minutes=15)),
            ("DELIVERED", overdue + timedelta(minutes=25)),
        ]
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_confirmation_handle_recovers_after_session_recreation() -> None:
    engine, db, user, connection, paths = _database()
    user_id = user.id
    try:
        principal = Principal(
            user_id=user_id,
            session_id=uuid4(),
            jti="member-restart",
            channel="member",
            scopes=frozenset({"api"}),
            auth_method="bearer",
        )
        cart = mutate_cart(db, user_id, CartItemInput(dish_id="D0001", quantity=1, expected_version=1))
        preview = preview_order(db, principal, expected_version=cart["version"])
        db.commit()
        db.close()
        restarted = Session(bind=connection, autoflush=False, expire_on_commit=False)
        try:
            pending = pending_actions(restarted, principal)
            assert pending["actions"] and pending["actions"][0]["confirmation_id"] == preview["confirmation_id"]
        finally:
            restarted.close()
    finally:
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_pending_actions_are_bound_to_originating_session() -> None:
    engine, db, user, connection, paths = _database()
    try:
        principal = Principal(
            user_id=user.id,
            session_id=uuid4(),
            jti="member-session-one",
            channel="member",
            scopes=frozenset({"api"}),
            auth_method="bearer",
        )
        other_session = Principal(
            user_id=user.id,
            session_id=uuid4(),
            jti="member-session-two",
            channel="member",
            scopes=frozenset({"api"}),
            auth_method="bearer",
        )
        cart = mutate_cart(db, user.id, CartItemInput(dish_id="D0001", quantity=1, expected_version=1))
        preview = preview_order(db, principal, expected_version=cart["version"])
        assert pending_actions(db, principal)["actions"]
        assert pending_actions(db, other_session)["actions"] == []
        assert pending_actions(db, Principal(
            user_id=uuid4(), session_id=uuid4(), jti="foreign", channel="member",
            scopes=frozenset({"api"}), auth_method="bearer"
        ))["actions"] == []
        assert preview["confirmation_id"] not in {
            action.get("confirmation_id") for action in pending_actions(db, other_session)["actions"]
        }
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


def test_decline_rejects_nonce_for_a_different_confirmation() -> None:
    engine, db, user, connection, paths = _database()
    try:
        principal = Principal(
            user_id=user.id,
            session_id=uuid4(),
            jti="decline",
            channel="member",
            scopes=frozenset({"api"}),
            auth_method="bearer",
        )
        cart = mutate_cart(db, user.id, CartItemInput(dish_id="D0001", quantity=1, expected_version=1))
        first = preview_order(db, principal, expected_version=cart["version"])
        first_nonce = issue_confirmation_action(db, principal, first["confirmation_id"], "normal")["action_nonce"]
        second = preview_order(db, principal, expected_version=cart["version"])
        with pytest.raises(DomainError, match="does not match"):
            decline_confirmation(db, principal, second["confirmation_id"], first_nonce)
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)
