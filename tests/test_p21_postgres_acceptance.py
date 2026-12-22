"""Acceptance tests that require the isolated PostgreSQL fixture."""

from __future__ import annotations

import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from backend.api import create_app
from backend.auth import decode_token
from backend.config import Settings, get_settings
from backend.models import SCHEMA, Address, Base, Cart, Dish, Order, StatusEvent, User
from backend.seed import ROOT, seed
from backend.service import cleanup_expired_eval_accounts
from backend.test_database_guard import open_disposable_test_engine, validate_disposable_test_database
from backend.worker import process_due_orders

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")


@pytest.fixture(scope="module")
def client() -> TestClient:
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not configured")
    settings = Settings(
        app_env="test",
        database_url="postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy_dev",
        test_database_url=TEST_DATABASE_URL,
        jwt_signing_key="test-only-signing-key-with-more-than-32-chars",
        allowed_origins=["http://testserver"],
        pgsslmode="disable",
        auth_rate_limit_per_minute=1000,
        eval_rate_limit_per_minute=1000,
        eval_global_rate_limit_per_minute=2000,
    )
    validate_disposable_test_database(settings)
    engine = open_disposable_test_engine(TEST_DATABASE_URL, settings.database_url)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)
    validate_disposable_test_database(settings)
    with engine.begin() as connection:
        Base.metadata.drop_all(connection)
        connection.execute(text(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))
    validate_disposable_test_database(settings)
    with engine.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
        Base.metadata.create_all(connection)
    validate_disposable_test_database(settings)
    seed(ROOT / "1797832421911-twiggy_genie_v1.zip", factory)
    app = create_app(settings, db_engine=engine, session_factory=factory)
    app.dependency_overrides[get_settings] = lambda: settings
    test_client = TestClient(app)
    try:
        yield test_client
    finally:
        test_client.close()
        validate_disposable_test_database(settings)
        with engine.begin() as connection:
            Base.metadata.drop_all(connection)
            connection.execute(text(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))
        engine.dispose()


def _profile() -> dict[str, object]:
    return {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}


def test_signup_profile_address_update_and_mcp_scope(client: TestClient) -> None:
    email = f"p21-{uuid.uuid4().hex}@example.com"
    response = client.post(
        "/api/auth/signup",
        json={"email": email, "password": "correct horse battery staple", "profile": _profile()},
    )
    assert response.status_code == 201
    api_token = response.json()["token"]
    headers = {"Authorization": f"Bearer {api_token}"}
    profile = client.get("/api/profile", headers=headers)
    assert profile.status_code == 200
    assert profile.json()["city"] == "Bengaluru"
    patched = client.patch(
        "/api/profile",
        headers=headers,
        json={"budget": 600, "expected_version": profile.json()["version"]},
    )
    assert patched.status_code == 200
    address = client.post(
        "/api/addresses",
        headers=headers,
        json={"label": "Home", "address_text": "Test address", "city": "Bengaluru", "lat": 12.97, "lng": 77.59},
    )
    assert address.status_code == 201
    selected = client.put(
        "/api/profile/address",
        headers=headers,
        json={"address_id": address.json()["id"], "expected_version": patched.json()["version"]},
    )
    assert selected.status_code == 200
    mcp = client.post("/api/auth/mcp-token", headers=headers, json={"channel": "external"})
    assert mcp.status_code == 200
    assert client.get("/api/profile", headers={"Authorization": f"Bearer {mcp.json()['token']}"}).status_code == 401


def test_cookie_logout_revokes_session_and_children(client: TestClient) -> None:
    email = f"logout-{uuid.uuid4().hex}@example.com"
    response = client.post(
        "/api/auth/signup",
        json={"email": email, "password": "correct horse battery staple", "profile": _profile()},
    )
    assert response.status_code == 201
    api_token = response.json()["token"]
    child_response = client.post(
        "/api/auth/mcp-token",
        headers={"Authorization": f"Bearer {api_token}"},
        json={"channel": "external"},
    )
    assert child_response.status_code == 200
    child_token = child_response.json()["token"]
    factory = client.app.state.session_factory
    settings = client.app.dependency_overrides[get_settings]()
    with factory() as session:
        child = decode_token(
            child_token,
            session,
            audience=settings.jwt_mcp_audience,
            required_scopes={"mcp"},
            settings=settings,
        )
        assert child.channel == "external"
    csrf = response.cookies.get("twiggy_csrf")
    assert csrf
    assert client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 204
    assert client.get("/api/profile").status_code == 401
    with factory() as session:
        with pytest.raises(HTTPException) as error:
            decode_token(
                child_token,
                session,
                audience=settings.jwt_mcp_audience,
                required_scopes={"mcp"},
                settings=settings,
            )
        assert error.value.status_code == 401


def test_mcp_child_expiry_never_exceeds_parent(client: TestClient) -> None:
    response = client.post(
        "/api/auth/signup",
        json={
            "email": f"expiry-{uuid.uuid4().hex}@example.com",
            "password": "correct horse battery staple",
            "profile": _profile(),
        },
    )
    assert response.status_code == 201
    api_token = response.json()["token"]
    child_response = client.post(
        "/api/auth/mcp-token",
        headers={"Authorization": f"Bearer {api_token}"},
        json={"channel": "genie"},
    )
    assert child_response.status_code == 200
    settings = client.app.dependency_overrides[get_settings]()
    with client.app.state.session_factory() as session:
        api = decode_token(
            api_token,
            session,
            audience=settings.jwt_audience,
            required_scopes={"api"},
            settings=settings,
        )
        child = decode_token(
            child_response.json()["token"],
            session,
            audience=settings.jwt_mcp_audience,
            required_scopes={"mcp"},
            settings=settings,
        )
        from backend.models import AuthSession

        parent_row = session.get(AuthSession, api.session_id)
        child_row = session.get(AuthSession, child.session_id)
        assert parent_row is not None and child_row is not None
        assert child_row.expires_at <= parent_row.expires_at


def test_concurrent_duplicate_signup_has_one_winner(client: TestClient) -> None:
    email = f"duplicate-{uuid.uuid4().hex}@example.com"

    def signup() -> int:
        return client.post(
            "/api/auth/signup",
            json={"email": email, "password": "correct horse battery staple", "profile": _profile()},
        ).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(lambda _: signup(), range(8)))
    assert statuses.count(201) == 1
    assert statuses.count(409) == 7


def test_concurrent_eval_issuance_creates_distinct_users(client: TestClient) -> None:
    def issue() -> str:
        response = client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500},
        )
        assert response.status_code == 200
        return response.json()["token"]

    with ThreadPoolExecutor(max_workers=15) as pool:
        tokens = list(pool.map(lambda _: issue(), range(15)))
    assert len(tokens) == len(set(tokens)) == 15


def test_expired_eval_cleanup_is_bounded_and_preserves_members(client: TestClient) -> None:
    response = client.post("/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500})
    assert response.status_code == 200
    factory = client.app.state.session_factory
    with factory() as session:
        eval_user = session.scalar(select(User).where(User.kind == "eval").order_by(User.created_at.desc()))
        assert eval_user is not None
        eval_user.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()
        removed = cleanup_expired_eval_accounts(session, batch_size=1)
        assert removed == 1
        assert session.scalar(select(User.id).where(User.kind == "eval", User.id == eval_user.id)) is None


def _signup_api_user(client: TestClient, *, budget: int | None) -> tuple[str, dict[str, str]]:
    response = client.post(
        "/api/auth/signup",
        json={
            "email": f"p31-{uuid.uuid4().hex}@example.com",
            "password": "correct horse battery staple",
            "profile": {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": budget},
        },
    )
    assert response.status_code == 201
    token = response.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    profile = client.get("/api/profile", headers=headers)
    assert profile.status_code == 200
    address = client.post(
        "/api/addresses",
        headers=headers,
        json={"label": "Home", "address_text": "P31 test address", "city": "Bengaluru", "lat": 12.97, "lng": 77.59},
    )
    assert address.status_code == 201
    selected = client.put(
        "/api/profile/address",
        headers=headers,
        json={"address_id": address.json()["id"], "expected_version": profile.json()["version"]},
    )
    assert selected.status_code == 200
    return token, headers


def _add_seed_dish_to_cart(client: TestClient, headers: dict[str, str]) -> tuple[str, str]:
    restaurants = client.get("/api/restaurants", headers=headers)
    assert restaurants.status_code == 200 and restaurants.json()["items"]
    restaurant_id = restaurants.json()["items"][0]["id"]
    menu = client.get(f"/api/restaurants/{restaurant_id}/menu", headers=headers)
    assert menu.status_code == 200 and menu.json()["items"]
    dish_id = min(menu.json()["items"], key=lambda item: item["price"])["id"]
    cart = client.get("/api/cart", headers=headers)
    assert cart.status_code == 200
    added = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": dish_id, "quantity": 1, "expected_version": cart.json()["version"]},
    )
    assert added.status_code == 200
    return restaurant_id, dish_id


def test_p32_postgres_preview_integrity_rejects_catalogue_and_address_changes(client: TestClient) -> None:
    _, headers = _signup_api_user(client, budget=5000)
    _, dish_id = _add_seed_dish_to_cart(client, headers)
    cart = client.get("/api/cart", headers=headers).json()
    preview = client.post("/api/orders/preview", headers=headers, json={"expected_version": cart["version"]})
    assert preview.status_code == 200
    factory = client.app.state.session_factory
    with factory() as session:
        dish = session.get(Dish, dish_id)
        assert dish is not None
        dish.price += 1
        session.commit()
    stale = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": preview.json()["confirmation_id"], "request_id": "p31-price"},
    )
    assert stale.status_code == 409
    with factory() as session:
        assert session.scalar(select(Order.id)) is None

    _, address_headers = _signup_api_user(client, budget=5000)
    _add_seed_dish_to_cart(client, address_headers)
    address_cart = client.get("/api/cart", headers=address_headers).json()
    address_preview = client.post(
        "/api/orders/preview", headers=address_headers, json={"expected_version": address_cart["version"]}
    )
    assert address_preview.status_code == 200
    addresses = client.get("/api/addresses", headers=address_headers)
    assert addresses.status_code == 200 and addresses.json()["items"]
    with factory() as session:
        address = session.get(Address, addresses.json()["items"][0]["id"])
        assert address is not None
        address.version += 1
        session.commit()
    stale_address = client.post(
        "/api/orders",
        headers=address_headers,
        json={"confirmation_id": address_preview.json()["confirmation_id"], "request_id": "p32-address"},
    )
    assert stale_address.status_code == 409
    with factory() as session:
        assert session.scalar(select(Order.id)) is None


def test_p32_postgres_ordinary_mutations_preserve_explicit_budget_cap(client: TestClient) -> None:
    _, headers = _signup_api_user(client, budget=5000)
    _, dish_id = _add_seed_dish_to_cart(client, headers)
    factory = client.app.state.session_factory
    cart = client.get("/api/cart", headers=headers).json()
    capped = client.post(
        "/api/cart/items",
        headers=headers,
        json={
            "dish_id": dish_id,
            "quantity": 1,
            "operation": "set",
            "expected_version": cart["version"],
            "constraints": {"max_total": 500},
        },
    )
    assert capped.status_code == 200
    widened = client.post(
        "/api/cart/items",
        headers=headers,
        json={
            "dish_id": dish_id,
            "quantity": 1,
            "operation": "set",
            "expected_version": capped.json()["version"],
            "constraints": {"max_total": 1000},
        },
    )
    assert widened.status_code == 200
    with factory() as session:
        settings = client.app.dependency_overrides[get_settings]()
        principal = decode_token(
            headers["Authorization"].split(" ", 1)[1], session,
            audience=settings.jwt_audience,
            required_scopes={"api"},
            settings=settings,
        )
        row = session.scalar(select(Cart).where(Cart.user_id == principal.user_id))
        assert row is not None and row.active_constraints["max_total"] == 500


def test_p31_postgres_browser_high_value_approvals_and_worker_catch_up(client: TestClient) -> None:
    _, headers = _signup_api_user(client, budget=None)
    restaurant_id, dish_id = _add_seed_dish_to_cart(client, headers)
    factory = client.app.state.session_factory
    with factory() as session:
        dish = session.get(Dish, dish_id)
        assert dish is not None
        dish.price = 2101
        session.commit()
    cart = client.get("/api/cart", headers=headers).json()
    preview = client.post("/api/orders/preview", headers=headers, json={"expected_version": cart["version"]})
    assert preview.status_code == 200
    confirmation_id = preview.json()["confirmation_id"]
    normal = client.post(
        "/api/confirmations/challenge", headers=headers, json={"confirmation_id": confirmation_id, "stage": "normal"}
    )
    assert normal.status_code == 200
    approved = client.post(
        "/api/confirmations/approve",
        headers=headers,
        json={
            "confirmation_id": confirmation_id,
            "stage": "normal",
            "action_nonce": normal.json()["action_nonce"],
        },
    )
    assert approved.status_code == 200
    high = client.post(
        "/api/confirmations/challenge", headers=headers, json={"confirmation_id": confirmation_id, "stage": "high"}
    )
    assert high.status_code == 200
    assert client.post(
        "/api/confirmations/approve",
        headers=headers,
        json={"confirmation_id": confirmation_id, "stage": "high", "action_nonce": high.json()["action_nonce"]},
    ).status_code == 200
    placed = client.post(
        "/api/orders", headers=headers, json={"confirmation_id": confirmation_id, "request_id": "p31-browser"}
    )
    assert placed.status_code == 201
    order_id = uuid.UUID(placed.json()["order_id"])
    with factory() as session:
        order = session.get(Order, order_id)
        assert order is not None
        order.next_transition_at = order.placed_at - timedelta(minutes=1)
        session.commit()
        assert process_due_orders(session, now=datetime.now(UTC) + timedelta(hours=1)) == 4
        session.commit()
        refreshed = session.get(Order, order_id)
        assert refreshed is not None and refreshed.state == "DELIVERED" and refreshed.next_transition_at is None
        events = session.scalars(
            select(StatusEvent).where(StatusEvent.order_id == order_id).order_by(StatusEvent.seq)
        ).all()
        assert [event.seq for event in events] == [1, 2, 3, 4, 5]
