"""Service-level P3 regression path using an isolated in-memory database."""

import os
import tempfile
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from backend.auth import Principal
from backend.commerce import (
    DomainError,
    cancel_order,
    get_order,
    mutate_cart,
    place_order,
    preview_order,
    search_dishes,
    search_restaurants,
    view_cart,
)
from backend.models import (
    Address,
    Allergen,
    Base,
    Cart,
    Dish,
    DishAllergen,
    Profile,
    Restaurant,
    User,
)
from backend.schemas import CartItemInput, Filters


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


def test_allergen_candidate_is_rejected_without_mutating_cart() -> None:
    engine, db, user, connection, paths = _database()
    try:
        user_id = user.id
        from backend.models import ProfileAllergen

        db.add(ProfileAllergen(user_id=user_id, slug="peanut"))
        db.commit()
        import pytest

        with pytest.raises(DomainError):
            mutate_cart(db, user_id, CartItemInput(dish_id="D0002", quantity=1, expected_version=1))
            assert not db.new
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)
