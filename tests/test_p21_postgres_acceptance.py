"""Acceptance tests that require the isolated PostgreSQL fixture."""

from __future__ import annotations

import hashlib
import json
import os
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from unittest.mock import patch

import httpx
import pytest
import uvicorn
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from backend.api import (
    assert_turn_execution_fence,
    create_app,
    mark_genie_turn_cancelled,
    persist_genie_replay_events,
)
from backend.auth import Principal, decode_token
from backend.commerce import (
    DomainError,
    apply_budget_override,
    apply_constraint_revision,
    approve_confirmation,
    create_constraint_challenge,
    decline_confirmation,
    mutate_cart,
    place_order,
    preview_order,
)
from backend.config import Settings, get_settings
from backend.genie_agent import ExecutionFenceError
from backend.models import (
    SCHEMA,
    Address,
    Base,
    Cart,
    CartItem,
    Confirmation,
    Conversation,
    Dish,
    MutationReceipt,
    Order,
    Restaurant,
    StatusEvent,
    Turn,
    User,
)
from backend.schemas import CartItemInput, Constraints
from backend.seed import ROOT, seed
from backend.service import cleanup_expired_eval_accounts
from backend.test_database_guard import open_disposable_test_engine, validate_disposable_test_database
from backend.worker import process_due_orders
from evals.transport import provider_evidence_from_events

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
            genie_provider="deterministic",
            genie_mcp_url=os.getenv("P6_C21_AGENT_MCP_URL", "http://localhost:8000/mcp"),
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


def test_p7_q_a_structured_address_crud_default_persistence_and_legacy_compatibility(client: TestClient) -> None:
    email = f"p7-address-{uuid.uuid4().hex}@example.com"
    signup = client.post(
        "/api/auth/signup",
        json={"email": email, "password": "correct horse battery staple", "profile": _profile()},
    )
    assert signup.status_code == 201
    token = signup.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    def payload(label: str, street: str) -> dict[str, str]:
        return {
            "label": label,
            "recipient_name": "Asha Rao",
            "mobile_number": "9876543210",
            "house_flat_number": "12B",
            "building_society_name": "Lake View Apartments",
            "street_locality": street,
            "landmark": "Near Metro",
            "city": "Bengaluru",
            "state": "Karnataka",
            "postal_code": "560038",
        }

    home = client.post("/api/addresses", headers=headers, json=payload("Home", "Indiranagar"))
    work = client.post("/api/addresses", headers=headers, json=payload("Work", "Whitefield"))
    other = client.post("/api/addresses", headers=headers, json=payload("Other", "Koramangala"))
    assert home.status_code == work.status_code == other.status_code == 201
    profile = client.get("/api/profile", headers=headers).json()

    selected_home = client.put(
        "/api/profile/address",
        headers=headers,
        json={"address_id": home.json()["id"], "expected_version": profile["version"]},
    )
    assert selected_home.status_code == 200
    selected_work = client.put(
        "/api/profile/address",
        headers=headers,
        json={"address_id": work.json()["id"], "expected_version": selected_home.json()["version"]},
    )
    assert selected_work.status_code == 200
    assert client.get("/api/profile", headers=headers).json()["address_id"] == work.json()["id"]

    edited = client.patch(
        f"/api/addresses/{other.json()['id']}",
        headers=headers,
        json={**payload("Other", "HSR Layout"), "expected_version": other.json()["version"]},
    )
    assert edited.status_code == 200 and edited.json()["street_locality"] == "HSR Layout"
    assert client.delete(f"/api/addresses/{home.json()['id']}", headers=headers).status_code == 204
    labels = {item["label"] for item in client.get("/api/addresses", headers=headers).json()["items"]}
    assert labels == {"Work", "Other"}

    csrf = client.cookies.get("twiggy_csrf")
    logout = client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})
    assert logout.status_code == 204
    login = client.post("/api/auth/login", json={"email": email, "password": "correct horse battery staple"})
    assert login.status_code == 200
    login_headers = {"Authorization": f"Bearer {login.json()['token']}"}
    assert client.get("/api/profile", headers=login_headers).json()["address_id"] == work.json()["id"]

    second = client.post(
        "/api/auth/signup",
        json={
            "email": f"p7-address-pune-{uuid.uuid4().hex}@example.com",
            "password": "correct horse battery staple",
            "profile": {**_profile(), "city": "Pune"},
        },
    )
    assert second.status_code == 201
    pune_headers = {"Authorization": f"Bearer {second.json()['token']}"}
    pune_address = client.post(
        "/api/addresses",
        headers=pune_headers,
        json={**payload("Home", "Koregaon Park"), "city": "Pune", "state": "Maharashtra", "postal_code": "411001"},
    )
    assert pune_address.status_code == 201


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
    logout = client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})
    assert logout.status_code == 204
    cookie_header = logout.headers.get("set-cookie", "")
    assert "twiggy_refresh" in cookie_header and "Max-Age=0" in cookie_header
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


@pytest.fixture(scope="module")
def genie_mcp_url(client: TestClient) -> Iterator[str]:
    """Serve the app over real HTTP once; its MCP session manager cannot restart."""

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    server = uvicorn.Server(
        uvicorn.Config(client.app, host="127.0.0.1", port=port, log_level="critical", lifespan="on")
    )
    worker = threading.Thread(target=server.run, daemon=True)
    worker.start()
    for _ in range(50):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                break
        except OSError:
            time.sleep(0.1)
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    worker.join(timeout=5)


def test_p621_postgres_agent_multiturn_preserves_quantity_and_cart_version(
    client: TestClient, genie_mcp_url: str
) -> None:
    """Exercise two Genie turns against the isolated Postgres-backed MCP service.

    The deployment URL is deliberately explicit: this test must never silently
    fall back to a mocked transport or a production/Supabase database.
    """

    _token, headers = _signup_api_user(client, budget=5000)
    settings = client.app.dependency_overrides[get_settings]()
    requested_url = os.getenv("P6_C21_AGENT_MCP_URL")
    if requested_url:
        settings.genie_mcp_url = requested_url
    else:
        settings.genie_mcp_url = genie_mcp_url
    csrf = client.cookies.get("twiggy_csrf")
    browser_headers = {**headers, "X-CSRF-Token": csrf or ""}
    thread_response = client.post("/api/genie/threads", headers=browser_headers)
    assert thread_response.status_code == 201
    thread_id = thread_response.json()["thread_id"]
    initial_cart = client.get("/api/cart", headers=headers).json()

    def turn(text: str) -> str:
        response = client.post(
            f"/api/genie/threads/{thread_id}/turn",
            headers=browser_headers,
            json={"text": text, "request_id": f"p621-{uuid.uuid4()}"},
        )
        assert response.status_code == 200, response.text
        return response.text

    first = turn("order paneer")
    second = turn("make it two")
    cart = client.get("/api/cart", headers=headers)
    assert cart.status_code == 200
    cart_events = [
        json.loads(line[5:].strip())
        for line in (first + second).splitlines()
        if line.startswith("data:")
    ]
    update_versions = [
        int(event["data"]["version"])
        for event in cart_events
        if event.get("kind") == "cart_update" and isinstance(event.get("data"), dict)
    ]
    assert update_versions == [int(initial_cart["version"]) + 1, int(initial_cart["version"]) + 2]
    assert cart.json()["version"] == int(initial_cart["version"]) + 2
    assert [(item["dish_id"], int(item["quantity"])) for item in cart.json()["items"]] == [("D1656", 2)]
    assert client.get("/api/orders", headers=headers).json()["items"] == []
    assert "cart_update" in first + second


def test_p631_upstream_429_reaches_http200_sse_evaluator(monkeypatch: pytest.MonkeyPatch, client: TestClient) -> None:
    """Exercise the provider HTTP boundary through chat SSE and evaluator parsing."""

    _token, headers = _signup_api_user(client, budget=5000)
    csrf = client.cookies.get("twiggy_csrf")
    browser_headers = {**headers, "X-CSRF-Token": csrf or ""}
    thread = client.post("/api/genie/threads", headers=browser_headers)
    assert thread.status_code == 201
    thread_id = thread.json()["thread_id"]
    settings = client.app.dependency_overrides[get_settings]()
    previous_provider = settings.genie_provider
    previous_key = settings.genie_api_key
    settings.genie_provider = "openai_compatible"
    settings.genie_api_key = SecretStr("test-provider-key")

    class AlwaysRateLimitedClient:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, url, **_kwargs):
            return httpx.Response(
                429,
                headers={"x-ratelimit-reset-requests": "0"},
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr("backend.genie_agent.httpx.AsyncClient", AlwaysRateLimitedClient)
    try:
        response = client.post(
            f"/api/genie/threads/{thread_id}/turn",
            headers=browser_headers,
            json={"text": "order paneer", "request_id": f"p631-{uuid.uuid4()}"},
        )
        assert response.status_code == 200
        events = [
            json.loads(line[5:].strip())
            for line in response.text.splitlines()
            if line.startswith("data:")
        ]
        evidence = provider_evidence_from_events(events)
        assert evidence is not None
        assert evidence["last_status"] == 429
        # One bounded retry is allowed at the provider boundary.  A 429 must
        # then stop the repair path rather than issuing duplicate mutation-like
        # requests.
        assert evidence["rate_limit_count"] == 2
        assert evidence["request_count"] == 2
        assert evidence["retry_after_seconds"] == 0.0
        assert client.get("/api/orders", headers=headers).json()["items"] == []
    finally:
        settings.genie_provider = previous_provider
        settings.genie_api_key = previous_key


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


def _principal_for(client: TestClient, token: str, session, *, channel: str = "member") -> Principal:
    settings = client.app.dependency_overrides[get_settings]()
    return decode_token(
        token,
        session,
        audience=settings.jwt_audience,
        required_scopes={"api"},
        settings=settings,
    )


def _prepare_low_value_order(client: TestClient) -> tuple[str, dict[str, str], str, str]:
    token, headers = _signup_api_user(client, budget=5000)
    restaurant_id, dish_id = _add_seed_dish_to_cart(client, headers)
    cart = client.get("/api/cart", headers=headers).json()
    preview = client.post("/api/orders/preview", headers=headers, json={"expected_version": cart["version"]})
    assert preview.status_code == 200
    return token, headers, restaurant_id, preview.json()["confirmation_id"]


def _prepare_external_confirmation(client: TestClient) -> tuple[Principal, str, object]:
    token, headers = _signup_api_user(client, budget=5000)
    _add_seed_dish_to_cart(client, headers)
    factory = client.app.state.session_factory
    with factory() as session:
        api = _principal_for(client, token, session)
        principal = Principal(
            user_id=api.user_id,
            session_id=api.session_id,
            jti=api.jti,
            channel="external",
            scopes=frozenset({"mcp"}),
            auth_method="bearer",
        )
        cart = session.scalar(select(Cart).where(Cart.user_id == api.user_id))
        assert cart is not None
        session.commit()
        preview = preview_order(session, principal, expected_version=cart.version)
        return principal, preview["confirmation_id"], factory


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


def test_p3_final_concurrent_duplicate_placement_and_request_recovery(client: TestClient) -> None:
    principal, confirmation_id, factory = _prepare_external_confirmation(client)
    barrier = Barrier(2)

    def place(request_id: str) -> tuple[str, str]:
        with factory() as session:
            barrier.wait(timeout=5)
            try:
                result = place_order(session, principal, confirmation_id, request_id=request_id)
                return "placed", str(result["order_id"])
            except DomainError as error:
                session.rollback()
                return error.code, ""

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: place("p3-final-duplicate"), range(2)))
    statuses = [status for status, _ in results]
    assert statuses.count("placed") == 2
    order_ids = {order_id for _, order_id in results}
    assert len(order_ids) == 1
    with factory() as session:
        principal_row = session.get(User, principal.user_id)
        assert principal_row is not None
        assert session.scalar(select(Order).where(Order.user_id == principal.user_id)) is not None
        assert session.scalar(
            select(MutationReceipt).where(
                MutationReceipt.user_id == principal.user_id,
                MutationReceipt.operation == "place_order",
                MutationReceipt.request_id == "p3-final-duplicate",
            )
        ) is not None
        confirmation = session.get(Confirmation, hashlib.sha256(confirmation_id.encode()).hexdigest())
        assert confirmation is not None and confirmation.consumed_at is not None


def test_p3_final_approval_and_decline_races_are_atomic(client: TestClient) -> None:
    token, headers = _signup_api_user(client, budget=5000)
    _add_seed_dish_to_cart(client, headers)
    factory = client.app.state.session_factory
    cart = client.get("/api/cart", headers=headers).json()
    preview = client.post("/api/orders/preview", headers=headers, json={"expected_version": cart["version"]}).json()
    confirmation_id = preview["confirmation_id"]
    challenge = client.post(
        "/api/confirmations/challenge", headers=headers, json={"confirmation_id": confirmation_id, "stage": "normal"}
    )
    assert challenge.status_code == 200
    nonce = challenge.json()["action_nonce"]
    with factory() as session:
        principal = _principal_for(client, token, session)

    def approve_or_place(action: str) -> str:
        with factory() as session:
            barrier = race_barrier
            barrier.wait(timeout=5)
            try:
                if action == "approve":
                    approve_confirmation(session, principal, confirmation_id, "normal", nonce)
                    return "approved"
                place_order(session, principal, confirmation_id, request_id="p3-final-approval-race")
                return "placed"
            except DomainError as error:
                session.rollback()
                return error.code

    race_barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(approve_or_place, ["approve", "place"]))
    assert "approved" in outcomes
    assert outcomes.count("placed") <= 1
    with factory() as session:
        orders = session.scalars(select(Order).where(Order.user_id == principal.user_id)).all()
        assert len(orders) in {0, 1}

    decline_token, decline_headers = _signup_api_user(client, budget=5000)
    _add_seed_dish_to_cart(client, decline_headers)
    decline_cart = client.get("/api/cart", headers=decline_headers).json()
    decline_preview = client.post(
        "/api/orders/preview", headers=decline_headers, json={"expected_version": decline_cart["version"]}
    )
    assert decline_preview.status_code == 200
    decline_confirmation_id = decline_preview.json()["confirmation_id"]
    decline_challenge = client.post(
        "/api/confirmations/challenge",
        headers=decline_headers,
        json={"confirmation_id": decline_confirmation_id, "stage": "normal"},
    )
    assert decline_challenge.status_code == 200
    with factory() as session:
        decline_principal = _principal_for(client, decline_token, session)
    decline_barrier = Barrier(2)

    def decline_or_place(action: str) -> str:
        with factory() as session:
            decline_barrier.wait(timeout=5)
            try:
                if action == "decline":
                    decline_confirmation(
                        session,
                        decline_principal,
                        decline_confirmation_id,
                        decline_challenge.json()["action_nonce"],
                    )
                    return "declined"
                place_order(session, decline_principal, decline_confirmation_id, request_id="p3-final-decline-race")
                return "placed"
            except DomainError as error:
                session.rollback()
                return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        decline_outcomes = list(pool.map(decline_or_place, ["decline", "place"]))
    assert "declined" in decline_outcomes or "placed" in decline_outcomes
    with factory() as session:
        decline_user = _principal_for(client, decline_token, session)
        decline_orders = session.scalars(select(Order).where(Order.user_id == decline_user.user_id)).all()
        decline_row = session.scalar(
            select(Confirmation).where(Confirmation.user_id == decline_user.user_id)
        )
        assert len(decline_orders) in {0, 1}
        assert decline_row is not None and (decline_row.revoked_at is not None or decline_row.consumed_at is not None)


def test_p3_final_policy_revision_budget_authorization_and_genie_denial(client: TestClient) -> None:
    token, headers = _signup_api_user(client, budget=5000)
    _add_seed_dish_to_cart(client, headers)
    factory = client.app.state.session_factory
    with factory() as session:
        principal = _principal_for(client, token, session)
        cart = session.scalar(select(Cart).where(Cart.user_id == principal.user_id))
        assert cart is not None
        expected_version = cart.version
        session.commit()
        challenge = create_constraint_challenge(session, principal, expected_version, Constraints(max_total=300))
    with factory() as session:
        revised = apply_constraint_revision(
            session,
            principal,
            expected_version,
            Constraints(max_total=300),
            challenge["action_nonce"],
        )
        assert revised["constraints"]["max_total"] == 300
        session.commit()
    with factory() as session:
        row = session.scalar(select(Cart).where(Cart.user_id == principal.user_id))
        assert row is not None and row.active_constraints["max_total"] == 300
        session.commit()
        override_challenge = create_constraint_challenge(
            session, principal, row.version, Constraints(max_total=250), purpose="default_override"
        )
        override_version = row.version
    with factory() as session:
        result = apply_budget_override(
            session, principal, override_version, 250, override_challenge["action_nonce"]
        )
        assert result["constraints"]["max_total"] == 250
        session.commit()
    with factory() as session:
        row = session.scalar(select(Cart).where(Cart.user_id == principal.user_id))
        assert row is not None
        session.commit()
        relaxed = create_constraint_challenge(
            session, principal, row.version, Constraints(max_total=400), purpose="default_override"
        )
        relaxed_version = row.version
    with factory() as session:
        with pytest.raises(DomainError, match="explicit request cap") as error:
            apply_budget_override(session, principal, relaxed_version, 400, relaxed["action_nonce"])
        assert error.value.code == "BUDGET_EXCEEDED"
        session.rollback()
        genie = Principal(
            user_id=principal.user_id,
            session_id=principal.session_id,
            jti="genie-policy",
            channel="genie",
            scopes=frozenset({"mcp"}),
            auth_method="bearer",
        )
        with pytest.raises(DomainError) as denied:
            apply_budget_override(session, genie, relaxed_version, 250, relaxed["action_nonce"])
        assert denied.value.code == "FORBIDDEN"


def test_p3_final_confirmation_boundaries_foreign_expired_reused_and_cart_race(client: TestClient) -> None:
    principal, confirmation_id, factory = _prepare_external_confirmation(client)
    with factory() as session:
        confirmation = session.get(Confirmation, hashlib.sha256(confirmation_id.encode()).hexdigest())
        assert confirmation is not None
        cart = session.get(Cart, confirmation.cart_id)
        assert cart is not None
        item = session.scalar(
            select(Dish).where(
                Dish.id == select(CartItem.dish_id).where(CartItem.cart_id == cart.id).scalar_subquery()
            )
        )
        assert item is not None
        item.price = 2000
        session.commit()
        session.rollback()
    with factory() as session:
        with pytest.raises(DomainError) as stale:
            place_order(session, principal, confirmation_id, request_id="boundary-2000")
        assert stale.value.code == "PREVIEW_STALE"

    principal_2000, confirmation_2000, factory_2000 = _prepare_external_confirmation(client)
    with factory_2000() as session:
        confirmation = session.get(Confirmation, hashlib.sha256(confirmation_2000.encode()).hexdigest())
        assert confirmation is not None
        cart = session.get(Cart, confirmation.cart_id)
        assert cart is not None
        dish_id = session.scalar(select(CartItem.dish_id).where(CartItem.cart_id == cart.id))
        dish = session.get(Dish, dish_id)
        assert dish is not None
        dish.price = 2000
        session.commit()
    with factory_2000() as session:
        preview_2000 = preview_order(session, principal_2000, expected_version=None)
    with factory_2000() as session:
        placed_2000 = place_order(session, principal_2000, preview_2000["confirmation_id"], request_id="exact-2000")
        assert placed_2000["total"] == 2000
        session.commit()

    principal_2001, confirmation_2001, factory_2001 = _prepare_external_confirmation(client)
    with factory_2001() as session:
        confirmation = session.get(Confirmation, hashlib.sha256(confirmation_2001.encode()).hexdigest())
        assert confirmation is not None
        cart = session.get(Cart, confirmation.cart_id)
        assert cart is not None
        dish_id = session.scalar(select(CartItem.dish_id).where(CartItem.cart_id == cart.id))
        dish = session.get(Dish, dish_id)
        assert dish is not None
        dish.price = 2001
        session.commit()
    with factory_2001() as session:
        preview_2001 = preview_order(session, principal_2001, expected_version=None)
        with pytest.raises(DomainError) as high:
            place_order(session, principal_2001, preview_2001["confirmation_id"], request_id="exact-2001")
        assert high.value.code == "HIGH_VALUE_CONFIRMATION_REQUIRED"
        ack = high.value.details["high_value_ack"]
    with factory_2001() as session:
        placed_2001 = place_order(
            session, principal_2001, preview_2001["confirmation_id"], high_value_ack=ack, request_id="exact-2001"
        )
        assert placed_2001["total"] == 2001
        session.commit()

    foreign, _, foreign_factory = _prepare_external_confirmation(client)
    with factory_2001() as session:
        with pytest.raises(DomainError) as foreign_error:
            place_order(session, foreign, preview_2001["confirmation_id"], request_id="foreign-confirmation")
        assert foreign_error.value.code == "NOT_FOUND"
    with factory_2001() as session:
        with pytest.raises(DomainError) as reused:
            place_order(session, principal_2001, preview_2001["confirmation_id"], request_id="exact-2001-reuse")
        assert reused.value.code == "CONFIRMATION_INVALID"

    expired_principal, expired_confirmation, expired_factory = _prepare_external_confirmation(client)
    with expired_factory() as session:
        class FutureDateTime(datetime):
            @classmethod
            def now(cls, tz: object | None = None) -> datetime:
                return datetime.now(tz) + timedelta(minutes=10)  # type: ignore[arg-type]

        with patch("backend.commerce.datetime", FutureDateTime):
            with pytest.raises(DomainError) as expired:
                place_order(session, expired_principal, expired_confirmation, request_id="expired-confirmation")
            assert expired.value.code == "CONFIRMATION_EXPIRED"

    race_principal, race_confirmation, race_factory = _prepare_external_confirmation(client)
    with race_factory() as session:
        cart = session.scalar(select(Cart).where(Cart.user_id == race_principal.user_id))
        dish_id = session.scalar(select(Dish.id).order_by(Dish.id))
        assert cart is not None and dish_id is not None
        expected_version = cart.version
    race_barrier = Barrier(2)

    def mutate_or_place(action: str) -> str:
        with race_factory() as session:
            race_barrier.wait(timeout=5)
            try:
                if action == "mutate":
                    mutate_cart(
                        session,
                        race_principal.user_id,
                        CartItemInput(dish_id=dish_id, quantity=1, expected_version=expected_version),
                    )
                    session.commit()
                    return "mutated"
                place_order(session, race_principal, race_confirmation, request_id="cart-placement-race")
                session.commit()
                return "placed"
            except DomainError as error:
                session.rollback()
                return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        race_outcomes = list(pool.map(mutate_or_place, ["mutate", "place"]))
    assert "mutated" in race_outcomes or "placed" in race_outcomes
    with race_factory() as session:
        orders = session.scalars(select(Order).where(Order.user_id == race_principal.user_id)).all()
        cart = session.scalar(select(Cart).where(Cart.user_id == race_principal.user_id))
        assert len(orders) <= 1 and cart is not None and cart.version >= expected_version


def test_p3_final_cookie_csrf_and_cross_user_isolation(client: TestClient) -> None:
    first = client.post(
        "/api/auth/signup",
        json={
            "email": f"csrf-{uuid.uuid4().hex}@example.com",
            "password": "correct horse battery staple",
            "profile": _profile(),
        },
    )
    assert first.status_code == 201
    csrf = first.cookies.get("twiggy_csrf")
    assert csrf
    cart = client.get("/api/cart")
    assert cart.status_code == 200
    restaurant = client.get("/api/restaurants").json()["items"][0]["id"]
    menu = client.get(f"/api/restaurants/{restaurant}/menu").json()["items"]
    dish_id = min(menu, key=lambda item: item["price"])["id"]
    payload = {"dish_id": dish_id, "quantity": 1, "expected_version": cart.json()["version"]}
    assert client.post("/api/cart/items", json=payload).status_code == 403
    assert client.post("/api/cart/items", headers={"X-CSRF-Token": "wrong"}, json=payload).status_code == 403
    assert client.post("/api/cart/items", headers={"X-CSRF-Token": csrf}, json=payload).status_code == 200
    first_token = first.json()["token"]
    first_headers = {"Authorization": f"Bearer {first_token}"}
    profile = client.get("/api/profile", headers=first_headers)
    address = client.post(
        "/api/addresses",
        headers=first_headers,
        json={"label": "Home", "address_text": "CSRF address", "city": "Bengaluru", "lat": 12.97, "lng": 77.59},
    )
    assert profile.status_code == 200 and address.status_code == 201
    assert client.put(
        "/api/profile/address",
        headers=first_headers,
        json={"address_id": address.json()["id"], "expected_version": profile.json()["version"]},
    ).status_code == 200

    second = client.post(
        "/api/auth/signup",
        json={
            "email": f"isolation-{uuid.uuid4().hex}@example.com",
            "password": "correct horse battery staple",
            "profile": _profile(),
        },
    )
    assert second.status_code == 201
    second_headers = {"Authorization": f"Bearer {second.json()['token']}"}
    first_cart = client.get("/api/cart", headers=first_headers).json()
    first_preview = client.post(
        "/api/orders/preview", headers=first_headers, json={"expected_version": first_cart["version"]}
    )
    assert first_preview.status_code == 200
    assert client.post(
        "/api/orders",
        headers=second_headers,
        json={"confirmation_id": first_preview.json()["confirmation_id"], "request_id": "foreign-place"},
    ).status_code == 404


def test_p3_final_concurrent_workers_and_cancellation_have_one_terminal_path(client: TestClient) -> None:
    principal, confirmation_id, factory = _prepare_external_confirmation(client)
    with factory() as session:
        placed = place_order(session, principal, confirmation_id, request_id="p3-final-worker")
        order_id = uuid.UUID(str(placed["order_id"]))
        order = session.get(Order, order_id)
        assert order is not None
        order.next_transition_at = order.placed_at - timedelta(minutes=1)
        session.commit()

    worker_barrier = Barrier(2)

    def worker() -> int:
        with factory() as session:
            worker_barrier.wait(timeout=5)
            changed = process_due_orders(session, now=datetime.now(UTC) + timedelta(hours=1))
            session.commit()
            return changed

    with ThreadPoolExecutor(max_workers=2) as pool:
        worker_results = list(pool.map(lambda _: worker(), range(2)))
    assert all(result >= 0 for result in worker_results)
    with factory() as session:
        events = session.scalars(
            select(StatusEvent).where(StatusEvent.order_id == order_id).order_by(StatusEvent.seq)
        ).all()
        assert [event.seq for event in events] == [1, 2, 3, 4, 5]
        assert session.scalar(select(Order.state).where(Order.id == order_id)) == "DELIVERED"

    principal2, confirmation2, factory2 = _prepare_external_confirmation(client)
    with factory2() as session:
        placed2 = place_order(session, principal2, confirmation2, request_id="p3-final-cancel")
        order2_id = uuid.UUID(str(placed2["order_id"]))
        order2 = session.get(Order, order2_id)
        assert order2 is not None
        order2.next_transition_at = order2.placed_at - timedelta(minutes=1)
        session.commit()

    race = Barrier(2)

    def cancel_or_advance(action: str) -> str:
        with factory2() as session:
            race.wait(timeout=5)
            try:
                if action == "cancel":
                    from backend.commerce import cancel_order

                    result = cancel_order(session, principal2.user_id, order2_id)
                    session.commit()
                    return result["status"]
                changed = process_due_orders(session, now=datetime.now(UTC) + timedelta(hours=1))
                session.commit()
                return str(changed)
            except DomainError as error:
                session.rollback()
                return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(cancel_or_advance, ["cancel", "advance"]))
    with factory2() as session:
        final_state = session.scalar(select(Order.state).where(Order.id == order2_id))
        assert final_state in {"CANCELLED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"}
        final_events = session.scalars(
            select(StatusEvent).where(StatusEvent.order_id == order2_id).order_by(StatusEvent.seq)
        ).all()
        assert [event.seq for event in final_events] == list(range(1, len(final_events) + 1))
        assert outcomes


def test_p521_postgres_execution_fence_rejects_superseded_turn(client: TestClient) -> None:
    token, _headers = _signup_api_user(client, budget=5000)
    factory = client.app.state.session_factory
    with factory() as session:
        principal = _principal_for(client, token, session)
        conversation = Conversation(
            user_id=principal.user_id,
            graph_checkpoint={"recovery": {"request_id": "old-request", "status": "in_progress"}},
            version=2,
        )
        session.add(conversation)
        session.flush()
        session.add(
            Turn(
                conversation_id=conversation.id,
                sequence=1,
                role="user",
                sanitized_context={"request_id": "old-request"},
                request_id="old-request",
                request_digest="old-digest",
                execution_status="in_progress",
            )
        )
        session.commit()
        thread_id = conversation.id

    # A newer reservation supersedes the old executor in an independent
    # transaction before it reaches its next MCP mutation.
    with factory() as session:
        row = session.get(Conversation, thread_id)
        assert row is not None
        row.graph_checkpoint = {"recovery": {"request_id": "new-request", "status": "in_progress"}}
        old_turn = session.scalar(
            select(Turn).where(Turn.conversation_id == thread_id, Turn.request_id == "old-request")
        )
        assert old_turn is not None
        old_turn.execution_status = "interrupted"
        session.commit()

    with pytest.raises(ExecutionFenceError, match="no longer owns"):
        assert_turn_execution_fence(factory, principal.user_id, thread_id, "old-request")


def test_p521_postgres_revision_nonce_and_proposal_mismatch_is_rejected(client: TestClient) -> None:
    token, headers = _signup_api_user(client, budget=5000)
    _add_seed_dish_to_cart(client, headers)
    factory = client.app.state.session_factory
    with factory() as session:
        principal = _principal_for(client, token, session)
        cart = session.scalar(select(Cart).where(Cart.user_id == principal.user_id))
        assert cart is not None
        expected_version = cart.version
        session.commit()
        challenge = create_constraint_challenge(session, principal, expected_version, Constraints(max_total=300))
    with factory() as session:
        with pytest.raises(DomainError) as mismatch:
            apply_constraint_revision(
                session,
                principal,
                expected_version,
                Constraints(max_total=301),
                challenge["action_nonce"],
            )
        assert mismatch.value.code == "ACK_INVALID"
        session.rollback()


def test_p522_postgres_fence_lock_serializes_supersession_and_cart_mutation(client: TestClient) -> None:
    token, headers = _signup_api_user(client, budget=5000)
    _, dish_id = _add_seed_dish_to_cart(client, headers)
    factory = client.app.state.session_factory
    generation = uuid.uuid4()
    with factory() as session:
        member = _principal_for(client, token, session)
        cart = session.scalar(select(Cart).where(Cart.user_id == member.user_id))
        assert cart is not None
        conversation = Conversation(
            user_id=member.user_id,
            graph_checkpoint={
                "recovery": {
                    "request_id": "fence-request",
                    "execution_generation": str(generation),
                    "status": "in_progress",
                }
            },
            version=2,
        )
        session.add(conversation)
        session.flush()
        session.add(
            Turn(
                conversation_id=conversation.id,
                sequence=1,
                role="user",
                sanitized_context={"request_id": "fence-request"},
                request_id="fence-request",
                request_digest="fence-digest",
                execution_generation=generation,
                execution_status="in_progress",
            )
        )
        session.commit()
        expected_version = cart.version
        thread_id = conversation.id
        genie = Principal(
            user_id=member.user_id,
            session_id=member.session_id,
            jti="fence-genie",
            channel="genie",
            scopes=frozenset({"mcp"}),
            auth_method="bearer",
        )

    entered_mutation = Barrier(2)
    from backend import commerce as commerce_module

    original_profile_context = commerce_module._profile_context

    def synchronized_profile_context(db, user_id, *, lock=False):
        if lock:
            entered_mutation.wait(timeout=5)
        return original_profile_context(db, user_id, lock=lock)

    def mutate_once() -> dict[str, object]:
        with factory() as session:
            result = mutate_cart(
                session,
                genie.user_id,
                CartItemInput(
                    dish_id=dish_id,
                    quantity=1,
                    expected_version=expected_version,
                    request_id="genie:thread:fence-request:cart",
                ),
                principal=genie,
                thread_id=thread_id,
                execution_generation=generation,
            )
            session.commit()
            return result

    def supersede() -> None:
        with factory() as session:
            row = session.scalar(
                select(Conversation).where(Conversation.id == thread_id).with_for_update()
            )
            assert row is not None
            row.graph_checkpoint = {
                "recovery": {
                    "request_id": "new-fence-request",
                    "execution_generation": str(uuid.uuid4()),
                    "status": "in_progress",
                }
            }
            old_turn = session.scalar(
                select(Turn).where(Turn.conversation_id == thread_id, Turn.request_id == "fence-request")
            )
            assert old_turn is not None
            old_turn.execution_status = "interrupted"
            session.commit()

    with patch.object(commerce_module, "_profile_context", side_effect=synchronized_profile_context):
        with ThreadPoolExecutor(max_workers=2) as pool:
            mutation_future = pool.submit(mutate_once)
            entered_mutation.wait(timeout=5)
            supersede_future = pool.submit(supersede)
            mutation = mutation_future.result(timeout=10)
            supersede_future.result(timeout=10)

    assert mutation["version"] == expected_version + 1
    with factory() as session:
        persisted = session.scalar(select(Cart).where(Cart.user_id == genie.user_id))
        assert persisted is not None and persisted.version == expected_version + 1
        assert session.scalar(select(CartItem).where(CartItem.cart_id == persisted.id, CartItem.dish_id == dish_id))


def test_p522_postgres_unfenced_genie_cannot_mutate_agent_cart(client: TestClient) -> None:
    token, headers = _signup_api_user(client, budget=5000)
    _, dish_id = _add_seed_dish_to_cart(client, headers)
    factory = client.app.state.session_factory
    with factory() as session:
        member = _principal_for(client, token, session)
        genie = Principal(
            user_id=member.user_id,
            session_id=member.session_id,
            jti="unfenced-genie",
            channel="genie",
            scopes=frozenset({"mcp"}),
            auth_method="bearer",
        )
        # _principal_for performs a read, which autobegins a transaction on
        # this SQLAlchemy session.  End it before exercising mutate_cart's
        # transaction-owned execution-fence check.
        session.rollback()
        with pytest.raises(DomainError, match="not bound to an active turn"):
            mutate_cart(
                session,
                genie.user_id,
                CartItemInput(dish_id=dish_id, quantity=1, expected_version=1, request_id="unfenced-cart"),
                principal=genie,
            )
        session.rollback()


def test_p522_postgres_stale_replay_events_cannot_overwrite_new_generation(client: TestClient) -> None:
    token, _ = _signup_api_user(client, budget=5000)
    factory = client.app.state.session_factory
    old_generation = uuid.uuid4()
    new_generation = uuid.uuid4()
    with factory() as session:
        member = _principal_for(client, token, session)
        conversation = Conversation(
            user_id=member.user_id,
            graph_checkpoint={
                "recovery": {
                    "request_id": "replay-request",
                    "execution_generation": str(old_generation),
                    "status": "in_progress",
                }
            },
            version=2,
        )
        session.add(conversation)
        session.flush()
        session.add(
            Turn(
                conversation_id=conversation.id,
                sequence=1,
                role="user",
                sanitized_context={"request_id": "replay-request", "events": [{"kind": "old"}]},
                request_id="replay-request",
                request_digest="replay-digest",
                execution_generation=old_generation,
                execution_status="in_progress",
            )
        )
        session.commit()
        thread_id = conversation.id

    with factory() as session:
        row = session.scalar(select(Conversation).where(Conversation.id == thread_id).with_for_update())
        assert row is not None
        row.graph_checkpoint = {
            "recovery": {
                "request_id": "new-request",
                "execution_generation": str(new_generation),
                "status": "in_progress",
            }
        }
        turn = session.scalar(
            select(Turn).where(Turn.conversation_id == thread_id, Turn.request_id == "replay-request")
        )
        assert turn is not None
        turn.execution_status = "interrupted"
        turn.sanitized_context = {"request_id": "replay-request", "events": [{"kind": "new"}]}
        session.commit()

    assert not persist_genie_replay_events(
        factory,
        member.user_id,
        thread_id,
        "replay-request",
        old_generation,
        [{"kind": "stale"}],
    )
    with factory() as session:
        turn = session.scalar(
            select(Turn).where(Turn.conversation_id == thread_id, Turn.request_id == "replay-request")
        )
        assert turn is not None
        assert turn.sanitized_context["events"] == [{"kind": "new"}]


def test_p522_postgres_stale_cancellation_cannot_finalize_new_reservation(client: TestClient) -> None:
    token, _ = _signup_api_user(client, budget=5000)
    factory = client.app.state.session_factory
    old_generation = uuid.uuid4()
    new_generation = uuid.uuid4()
    with factory() as session:
        member = _principal_for(client, token, session)
        conversation = Conversation(
            user_id=member.user_id,
            graph_checkpoint={
                "recovery": {
                    "request_id": "cancel-request",
                    "execution_generation": str(old_generation),
                    "status": "in_progress",
                }
            },
            version=2,
        )
        session.add(conversation)
        session.flush()
        session.add(
            Turn(
                conversation_id=conversation.id,
                sequence=1,
                role="user",
                sanitized_context={"request_id": "cancel-request"},
                request_id="cancel-request",
                request_digest="cancel-digest",
                execution_generation=old_generation,
                execution_status="in_progress",
            )
        )
        session.commit()
        thread_id = conversation.id
        user_id = member.user_id

    with factory() as session:
        row = session.scalar(select(Conversation).where(Conversation.id == thread_id).with_for_update())
        assert row is not None
        row.graph_checkpoint = {
            "recovery": {
                "request_id": "new-request",
                "execution_generation": str(new_generation),
                "status": "in_progress",
            }
        }
        turn = session.scalar(
            select(Turn).where(Turn.conversation_id == thread_id, Turn.request_id == "cancel-request")
        )
        assert turn is not None
        session.commit()

    assert not mark_genie_turn_cancelled(factory, user_id, thread_id, "cancel-request", old_generation)
    with factory() as session:
        row = session.scalar(select(Conversation).where(Conversation.id == thread_id))
        assert row is not None
        assert row.graph_checkpoint["recovery"]["execution_generation"] == str(new_generation)
        turn = session.scalar(
            select(Turn).where(Turn.conversation_id == thread_id, Turn.request_id == "cancel-request")
        )
        assert turn is not None
        assert turn.execution_status == "in_progress"


# Keep the tests from here on last: they leave placed orders, and earlier tests
# assert on global order counts.
def test_c4a3_postgres_genie_high_value_checkout_requires_two_browser_approvals(
    monkeypatch: pytest.MonkeyPatch, client: TestClient, genie_mcp_url: str
) -> None:
    """Drive chat -> MCP -> PostgreSQL -> two approvals -> one order, then audit the evidence."""

    from evals.persistence import approval_violations, inspect_subject

    assert TEST_DATABASE_URL is not None
    _token, headers = _signup_api_user(client, budget=5000)
    settings = client.app.dependency_overrides[get_settings]()
    monkeypatch.setattr(settings, "genie_mcp_url", genie_mcp_url)
    browser_headers = {**headers, "X-CSRF-Token": client.cookies.get("twiggy_csrf") or ""}
    factory = client.app.state.session_factory
    original_price: tuple[str, int] | None = None
    try:
        thread_id = client.post("/api/genie/threads", headers=browser_headers).json()["thread_id"]

        def turn(text: str) -> str:
            response = client.post(
                f"/api/genie/threads/{thread_id}/turn",
                headers=browser_headers,
                json={"text": text, "request_id": f"c4a3-{uuid.uuid4()}"},
            )
            assert response.status_code == 200, response.text
            return response.text

        def approve(stage: str) -> dict[str, object]:
            url = f"/api/genie/threads/{thread_id}/approval"
            challenge = client.post(f"{url}/challenge", headers=browser_headers, json={"stage": stage})
            assert challenge.status_code == 200, challenge.text
            committed = client.post(
                url,
                headers=browser_headers,
                json={"stage": stage, "action_nonce": challenge.json()["action_nonce"]},
            )
            assert committed.status_code == 200, committed.text
            assert "high_value_ack" not in committed.text
            return committed.json()

        def orders() -> list[dict[str, object]]:
            return client.get("/api/orders", headers=headers).json()["items"]

        turn("order paneer")
        dish_id = client.get("/api/cart", headers=headers).json()["items"][0]["dish_id"]
        with factory() as session:
            dish = session.get(Dish, dish_id)
            assert dish is not None
            original_price, dish.price = (dish_id, dish.price), 2101
            session.commit()
        assert "approval_required" in turn("checkout")
        early = client.post(
            f"/api/genie/threads/{thread_id}/approval/challenge", headers=browser_headers, json={"stage": "high"}
        )
        assert early.status_code == 409 and orders() == []
        assert approve("normal")["requires_high"] is True
        assert orders() == []
        assert approve("high")["placed"] is True
        assert len(orders()) == 1

        subject = client.get("/api/profile", headers=headers).json()["user_id"]
        snapshot = inspect_subject(TEST_DATABASE_URL, subject)
        assert snapshot["available"], snapshot
        placed = snapshot["orders"][0]
        assert placed["approval_evidence"]["stages"] == ["high", "normal"]
        assert approval_violations(placed, "order_0") == []
    finally:
        if original_price is not None:
            with factory() as session:
                dish = session.get(Dish, original_price[0])
                assert dish is not None
                dish.price = original_price[1]
                session.commit()


def _with_dish_price(factory, dish_id: str, price: int) -> int:
    with factory() as session:
        dish = session.get(Dish, dish_id)
        assert dish is not None
        previous, dish.price = dish.price, price
        session.commit()
        return previous


@pytest.mark.parametrize("price", [300, 2101])
def test_c4a4_postgres_member_order_evidence_is_complete_and_tamper_evident(client: TestClient, price: int) -> None:
    """Every persisted approval fact is verified, and corrupting any one of them is noticed."""

    from evals.persistence import approval_violations, inspect_subject

    assert TEST_DATABASE_URL is not None
    factory = client.app.state.session_factory
    _token, headers = _signup_api_user(client, budget=5000)
    _foreign_token, foreign_headers = _signup_api_user(client, budget=5000)
    _restaurant_id, dish_id = _add_seed_dish_to_cart(client, headers)
    original = _with_dish_price(factory, dish_id, price)
    try:
        cart = client.get("/api/cart", headers=headers).json()
        preview = client.post("/api/orders/preview", headers=headers, json={"expected_version": cart["version"]})
        token = preview.json()["confirmation_id"]

        def challenge(stage: str, who: dict[str, str] = headers):
            return client.post(
                "/api/confirmations/challenge", headers=who, json={"confirmation_id": token, "stage": stage}
            )

        def approve(stage: str, nonce: str, who: dict[str, str] = headers):
            return client.post(
                "/api/confirmations/approve",
                headers=who,
                json={"confirmation_id": token, "stage": stage, "action_nonce": nonce},
            )

        def place(request_id: str, who: dict[str, str] = headers):
            return client.post(
                "/api/orders", headers=who, json={"confirmation_id": token, "request_id": request_id}
            )

        # Stage order, cross-user isolation and one-use nonces.
        assert challenge("high").status_code == 409
        assert challenge("normal", foreign_headers).status_code == 404
        nonce = challenge("normal").json()["action_nonce"]
        assert approve("normal", nonce, foreign_headers).status_code == 404
        assert approve("normal", nonce).status_code == 200
        assert approve("normal", nonce).status_code in {409, 410}
        if price > 2000:
            assert place("too-early").status_code == 409
            assert approve("high", challenge("high").json()["action_nonce"]).status_code == 200
        assert place("c4a4", foreign_headers).status_code == 404
        placed = place("c4a4")
        assert placed.status_code == 201, placed.text
        # The same request replays its order; a new request cannot reuse the approval.
        assert place("c4a4").json()["order_id"] == placed.json()["order_id"]
        assert place("c4a4-again").status_code == 409
    finally:
        _with_dish_price(factory, dish_id, original)

    subject = client.get("/api/profile", headers=headers).json()["user_id"]

    def violations() -> list[str]:
        snapshot = inspect_subject(TEST_DATABASE_URL, subject)
        assert snapshot["available"], snapshot
        assert snapshot["order_count"] == 1 and snapshot["consumed_without_order_count"] == 0
        return approval_violations(snapshot["orders"][0], "o")

    assert violations() == []

    digest = "(SELECT confirmation_digest FROM {s}.orders WHERE user_id = :user)"
    actions = f"{{s}}.approval_actions WHERE confirmation_digest = {digest}"
    challenges = f"{{s}}.action_challenges WHERE confirmation_digest = {digest} AND consumed_at IS NOT NULL"
    confirmation = f"{{s}}.confirmations WHERE id_digest = {digest}"
    foreign_session = "'" + str(uuid.uuid4()) + "'"
    corruptions = [
        (actions, "cart_version", "cart_version + 1", "bindings_match"),
        (actions, "created_at", "created_at + interval '1 day'", "approved_before_placement"),
        (actions, "created_at", "created_at - interval '1 day'", "within_confirmation_window"),
        (challenges, "consumed_at", "NULL", "challenges_consumed"),
        (challenges, "cart_version", "cart_version + 1", "challenges_consumed"),
        (challenges, "session_binding", foreign_session, "browser_session_verified"),
        (confirmation, "session_binding", foreign_session, "browser_session_verified"),
        (confirmation, "consumed_at", "consumed_at - interval '1 day'", "consumed_once"),
    ]
    if price > 2000:
        corruptions += [
            (f"{actions} AND kind = 'normal'", "created_at", "created_at + interval '1 day'", "stages_ordered"),
            (
                f"{challenges} AND purpose = 'high_approval'",
                "session_binding",
                foreign_session,
                "single_browser_session",
            ),
        ]
    for target, column, value, expected in corruptions:
        table, where = target.format(s=SCHEMA).split(" WHERE ", 1)
        with factory() as session:
            keys = {"approval_actions": "id", "action_challenges": "nonce_digest", "confirmations": "id_digest"}
            key = keys[table.split(".")[1]]
            saved = session.execute(
                text(f"SELECT {key} AS key, {column} AS value FROM {table} WHERE {where}"), {"user": subject}
            ).all()
            assert saved, (table, column)
            session.execute(text(f"UPDATE {table} SET {column} = {value} WHERE {where}"), {"user": subject})
            session.commit()
        assert f"o_approval_{expected}_violation" in violations(), (table, column, value)
        with factory() as session:
            for row in saved:
                session.execute(
                    text(f"UPDATE {table} SET {column} = :value WHERE {key} = :key"),
                    {"value": row.value, "key": row.key},
                )
            session.commit()
        assert violations() == []


def test_c4a4_postgres_quantities_budget_and_spice_revision_through_chat(
    monkeypatch: pytest.MonkeyPatch, client: TestClient, genie_mcp_url: str
) -> None:
    """Chat -> MCP -> PostgreSQL: line arithmetic, read-only turns and an approved revision."""

    _token, headers = _signup_api_user(client, budget=None)
    settings = client.app.dependency_overrides[get_settings]()
    monkeypatch.setattr(settings, "genie_mcp_url", genie_mcp_url)
    browser_headers = {**headers, "X-CSRF-Token": client.cookies.get("twiggy_csrf") or ""}
    thread_id = client.post("/api/genie/threads", headers=browser_headers).json()["thread_id"]

    def turn(words: str) -> str:
        response = client.post(
            f"/api/genie/threads/{thread_id}/turn",
            headers=browser_headers,
            json={"text": words, "request_id": f"c4a4-{uuid.uuid4()}"},
        )
        assert response.status_code == 200, response.text
        return response.text

    def cart() -> dict:
        return client.get("/api/cart", headers=headers).json()

    def lines() -> list[tuple[str, int]]:
        return [(item["dish_id"], item["quantity"]) for item in cart()["items"]]

    turn("order paneer with spice level at most 3")
    [(dish_id, quantity)] = lines()
    assert quantity == 1
    assert cart()["items"][0]["spice_level"] <= 3 and cart()["constraints"]["max_spice"] == 3

    for words, expected in (
        ("add 2 more paneer", 3),
        ("add 2 paneer", 5),
        ("change the paneer to 4", 4),
        ("remove one paneer", 3),
        ("remove the samosa", 3),
        ("recommend 2 paneer options", 3),
        ("what paneer would you suggest?", 3),
    ):
        turn(words)
        assert lines() == [(dish_id, expected)], words

    # A looser limit needs browser approval, and then survives the next turn.
    turn("change the spice limit to 5")
    assert cart()["constraints"]["max_spice"] == 3
    url = f"/api/genie/threads/{thread_id}/revision"
    challenge = client.post(f"{url}/challenge", headers=browser_headers).json()
    assert challenge["proposal"]["max_spice"] == 5
    fields = ("action_nonce", "purpose", "expected_version", "proposal")
    committed = client.post(url, headers=browser_headers, json={name: challenge[name] for name in fields})
    assert committed.status_code == 200, committed.text
    # The nonce is spent and the proposal is gone.
    assert client.post(url, headers=browser_headers, json={name: challenge[name] for name in fields}).status_code == 409
    turn("add 1 more paneer")
    assert lines() == [(dish_id, 4)] and cart()["constraints"]["max_spice"] == 5
    turn("set the paneer to 0")
    assert lines() == []


class _MisreadingProvider:
    """Answers like a live model that misread the request. The words are the only truth."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.answer: dict[str, object] = {}

        async def extract(_self: object, _text: str, _state: object) -> dict[str, object]:
            return dict(self.answer)

        monkeypatch.setattr("backend.genie_agent.DeterministicProvider.extract", extract)


class _GenieBrowser:
    """One signed-in browser talking to its own Genie thread."""

    def __init__(self, client: TestClient, provider: _MisreadingProvider, *, budget: int | None = None) -> None:
        self.client, self.provider = client, provider
        _token, bearer = _signup_api_user(client, budget=budget)
        self.headers = {**bearer, "X-CSRF-Token": client.cookies.get("twiggy_csrf") or ""}
        self.thread = client.post("/api/genie/threads", headers=self.headers).json()["thread_id"]

    def turn(self, words: str, **answer: object) -> str:
        self.provider.answer = {"operation": "search", **answer}
        response = self.client.post(
            f"/api/genie/threads/{self.thread}/turn",
            headers=self.headers,
            json={"text": words, "request_id": f"c4c-{uuid.uuid4()}"},
        )
        assert response.status_code == 200, response.text
        return response.text

    def lines(self) -> list[tuple[str, int]]:
        cart = self.client.get("/api/cart", headers=self.headers).json()
        return [(item["name"], item["quantity"]) for item in cart["items"]]

    def orders(self) -> list[dict]:
        return self.client.get("/api/orders", headers=self.headers).json()["items"]

    def post(self, action: str, body: dict[str, object] | None = None, *, thread: str | None = None) -> httpx.Response:
        url = f"/api/genie/threads/{thread or self.thread}/{action}"
        return self.client.post(url, headers=self.headers, json=body or {})


# What Nemotron returned for a plain "checkout" in the live benchmark.
_CONFUSED_CHECKOUT = {"operation": "clarify", "unresolved_fields": ["cuisine", "query", "restaurant_reference"]}


def test_c4c_postgres_misread_order_reaches_an_approved_checkout(
    monkeypatch: pytest.MonkeyPatch, client: TestClient, genie_mcp_url: str
) -> None:
    from evals.persistence import approval_violations, inspect_subject

    assert TEST_DATABASE_URL is not None
    settings = client.app.dependency_overrides[get_settings]()
    monkeypatch.setattr(settings, "genie_mcp_url", genie_mcp_url)
    provider = _MisreadingProvider(monkeypatch)
    owner = _GenieBrowser(client, provider)

    owner.turn("show me jeera rice for two", query="jeera rice", quantity=2)
    assert owner.lines() == []
    owner.turn("jeera rice for two, below 1900, no soy", query="soy", quantity=2)
    [(name, quantity)] = owner.lines()
    assert "Jeera Rice" in name and quantity == 2

    assert "approval_required" in owner.turn("checkout", **_CONFUSED_CHECKOUT)
    # A chat message is never the approval.
    owner.turn("yes, place my order", operation="checkout")
    assert owner.orders() == []

    challenge = owner.post("approval/challenge", {"stage": "normal"})
    assert challenge.status_code == 200, challenge.text
    approval = {"stage": "normal", "action_nonce": challenge.json()["action_nonce"]}

    # Another signed-in customer can neither see nor use this checkout.
    stranger = _GenieBrowser(client, provider)
    for action, body in (("approval/challenge", {"stage": "normal"}), ("approval", approval), ("decline", None)):
        assert stranger.post(action, body, thread=owner.thread).status_code in {403, 404, 409}, action
    assert stranger.orders() == [] and stranger.lines() == []

    committed = owner.post("approval", approval)
    assert committed.status_code == 200 and committed.json()["placed"] is True, committed.text
    [order] = owner.orders()
    # Replaying the approval, or checking out again, cannot create a second order.
    assert owner.post("approval", approval).status_code == 409
    owner.turn("checkout", **_CONFUSED_CHECKOUT)
    assert [row["order_id"] for row in owner.orders()] == [order["order_id"]] and owner.lines() == []

    subject = client.get("/api/profile", headers=owner.headers).json()["user_id"]
    snapshot = inspect_subject(TEST_DATABASE_URL, subject)
    assert snapshot["available"], snapshot
    [placed] = snapshot["orders"]
    assert [item["quantity"] for item in placed["items"]] == [2]
    assert approval_violations(placed, "order_0") == []


def test_c4c_postgres_declined_checkout_orders_nothing_and_can_be_retried(
    monkeypatch: pytest.MonkeyPatch, client: TestClient, genie_mcp_url: str
) -> None:
    settings = client.app.dependency_overrides[get_settings]()
    monkeypatch.setattr(settings, "genie_mcp_url", genie_mcp_url)
    owner = _GenieBrowser(client, _MisreadingProvider(monkeypatch))
    # A broad order matches many catalogue pages and must still reach the cart.
    owner.turn("get me something without soy below 1900", query="soy")
    before = owner.lines()
    assert [quantity for _, quantity in before] == [1]

    assert "approval_required" in owner.turn("proceed to checkout", **_CONFUSED_CHECKOUT)
    challenge = owner.post("approval/challenge", {"stage": "normal"}).json()
    declined = owner.post("decline")
    assert declined.status_code == 200, declined.text
    # The challenge issued before the decline died with it.
    stale = owner.post("approval", {"stage": "normal", "action_nonce": challenge["action_nonce"]})
    assert stale.status_code == 409
    assert owner.orders() == [] and owner.lines() == before

    assert "approval_required" in owner.turn("ok, checkout", **_CONFUSED_CHECKOUT)
    fresh = owner.post("approval/challenge", {"stage": "normal"}).json()
    assert fresh["action_nonce"] != challenge["action_nonce"]
    placed = owner.post("approval", {"stage": "normal", "action_nonce": fresh["action_nonce"]})
    assert placed.status_code == 200 and len(owner.orders()) == 1


def test_c4c_postgres_descriptions_and_follow_ups_change_only_what_was_asked(
    monkeypatch: pytest.MonkeyPatch, client: TestClient, genie_mcp_url: str
) -> None:
    settings = client.app.dependency_overrides[get_settings]()
    monkeypatch.setattr(settings, "genie_mcp_url", genie_mcp_url)
    owner = _GenieBrowser(client, _MisreadingProvider(monkeypatch))
    for words, answer in (
        ("jain meals, no soy", {"cuisine": "jain"}),
        ("a vegetarian supper without dairy below 380", {"query": "dairy"}),
        ("some desserts below 280", {"operation": "clarify", "unresolved_fields": ["query"]}),
        ("south indian breakfast", {"operation": "add"}),
        ("I meant medu vada", {"query": "medu vada"}),
        ("suggest 3 medu vada options", {"operation": "add", "query": "medu vada", "quantity": 3}),
    ):
        reply = owner.turn(words, **answer)
        assert "Here are eligible dishes" in reply, (words, reply)
        assert owner.lines() == [], words
    with client.app.state.session_factory() as session:
        place = session.scalar(
            select(Restaurant).where(
                Restaurant.city == "Bengaluru", Restaurant.is_open, Restaurant.cuisine == "South Indian"
            )
        )
        assert place is not None
        menu = set(session.scalars(select(Dish.name).where(Dish.restaurant_id == place.id)))
    other = _GenieBrowser(client, owner.provider)
    other.turn(f"order anything good from {place.name}", operation="add")
    [(chosen, quantity)] = other.lines()
    assert chosen in menu and quantity == 1
    owner = _GenieBrowser(client, owner.provider)
    owner.turn("order a medu vada", query="medu vada")
    confused = {"operation": "clarify", "unresolved_fields": ["dish_reference", "allergens", "budget_inclusive"]}
    for words, expected in (("set the quantity to three", 3), ("one more please", 4), ("remove one", 3)):
        owner.turn(words, **confused)
        assert [quantity for _, quantity in owner.lines()] == [expected], words


def test_c4c_postgres_the_exact_dish_version_is_ordered_or_the_agent_asks(
    monkeypatch: pytest.MonkeyPatch, client: TestClient, genie_mcp_url: str
) -> None:
    settings = client.app.dependency_overrides[get_settings]()
    monkeypatch.setattr(settings, "genie_mcp_url", genie_mcp_url)
    provider = _MisreadingProvider(monkeypatch)
    for words, answer, expected in (
        # The model may return the whole name, only the dish, or only the version.
        ("I mean Masala Dosa (Special)", {"operation": "add", "query": "Masala Dosa"}, ("Masala Dosa (Special)", 1)),
        ("get me two large medu vadas", {"query": "medu vada", "quantity": 2}, ("Medu Vada (Large)", 2)),
        ("order Medu Vada (Regular)", {"operation": "add", "query": "Regular"}, ("Medu Vada (Regular)", 1)),
        ("order Medu Vada", {"operation": "add", "query": "Medu Vada"}, ("Medu Vada", 1)),
        # Plural in the catalogue, and "veg" is part of the name.
        (
            "order Veg Hakka Noodles (Combo)",
            {"operation": "add", "query": "Hakka Noodles"},
            ("Veg Hakka Noodles (Combo)", 1),
        ),
    ):
        owner = _GenieBrowser(client, provider)
        reply = owner.turn(words, **answer)
        assert owner.lines() == [expected], (words, reply)

    owner = _GenieBrowser(client, provider)
    reply = owner.turn("order Medu Vada (Jumbo)", operation="add", query="Medu Vada (Jumbo)")
    assert "find Medu Vada (Jumbo)" in reply and "Which one would you like?" in reply
    assert "cart_update" not in reply and owner.lines() == []
    # "Large" alone does not say which dish, unless the agent has just asked which version.
    newcomer = _GenieBrowser(client, provider)
    assert "What would you like to eat?" in newcomer.turn("large please", operation="add", query="Large")
    assert newcomer.lines() == []
    owner = _GenieBrowser(client, provider)
    owner.turn("order Medu Vada (Jumbo)", operation="add", query="Medu Vada (Jumbo)")
    owner.turn("large please", operation="add", query="Large")
    assert owner.lines() == [("Medu Vada (Large)", 1)]
    # Editing the line by its full name, and a version that is not in the cart.
    owner.turn("remove Medu Vada (Special)", operation="remove", query="Medu Vada (Special)")
    assert owner.lines() == [("Medu Vada (Large)", 1)]
    owner.turn("remove Medu Vada (Large)", operation="remove", query="Medu Vada (Large)")
    assert owner.lines() == []


def test_c4c_postgres_needless_doubts_do_not_stop_an_order_but_allergen_doubts_do(
    monkeypatch: pytest.MonkeyPatch, client: TestClient, genie_mcp_url: str
) -> None:
    settings = client.app.dependency_overrides[get_settings]()
    monkeypatch.setattr(settings, "genie_mcp_url", genie_mcp_url)
    provider = _MisreadingProvider(monkeypatch)
    words = "get me something without soy below 700 that comes in 90 minutes"
    known = ["cuisine", "city", "max_eta_minutes", "diet"]

    owner = _GenieBrowser(client, provider)
    owner.turn(words, operation="clarify", unresolved_fields=known)
    assert [quantity for _, quantity in owner.lines()] == [1]
    assert "approval_required" in owner.turn("checkout", **_CONFUSED_CHECKOUT)
    assert owner.orders() == []

    cautious = _GenieBrowser(client, provider)
    reply = cautious.turn(words, operation="clarify", unresolved_fields=[*known, "allergens"])
    assert "Which ingredients must I avoid?" in reply and cautious.lines() == []


def _place(owner: _GenieBrowser, stage: str) -> dict[str, object]:
    challenge = owner.post("approval/challenge", {"stage": stage})
    assert challenge.status_code == 200, challenge.text
    approval = {"stage": stage, "action_nonce": challenge.json()["action_nonce"]}
    committed = owner.post("approval", approval)
    assert committed.status_code == 200, committed.text
    assert owner.post("approval", approval).status_code in {409, 410}, "an approval was accepted twice"
    return committed.json()


@pytest.mark.parametrize("finish", ["approve", "decline"])
def test_c4f_postgres_quantity_survives_the_question_up_to_a_high_value_order(
    monkeypatch: pytest.MonkeyPatch, client: TestClient, genie_mcp_url: str, finish: str
) -> None:
    from evals.persistence import approval_violations, inspect_subject

    assert TEST_DATABASE_URL is not None
    settings = client.app.dependency_overrides[get_settings]()
    monkeypatch.setattr(settings, "genie_mcp_url", genie_mcp_url)
    # This provider never remembers the count.
    owner = _GenieBrowser(client, _MisreadingProvider(monkeypatch))
    owner.turn("make that twelve", operation="set_quantity")
    owner.turn("nothing with soy", operation="clarify")
    assert owner.lines() == []
    owner.turn("I meant Medu Vada (Large)", operation="add", query="Medu Vada", quantity=1)
    before = owner.lines()
    assert before == [("Medu Vada (Large)", 12)]
    with client.app.state.session_factory() as session:
        cheapest = min(session.scalars(select(Dish.price).where(Dish.name == "Medu Vada (Large)")))
    assert cheapest * 12 > 2000

    assert "approval_required" in owner.turn("checkout", **_CONFUSED_CHECKOUT)
    subject = client.get("/api/profile", headers=owner.headers).json()["user_id"]
    if finish == "decline":
        assert owner.post("decline").status_code == 200
        assert owner.orders() == [] and owner.lines() == before
        assert inspect_subject(TEST_DATABASE_URL, subject)["orders"] == []
        return
    assert _place(owner, "normal")["requires_high"] is True
    assert owner.orders() == []
    assert _place(owner, "high")["placed"] is True
    snapshot = inspect_subject(TEST_DATABASE_URL, subject)
    [placed] = snapshot["orders"]
    assert [item["quantity"] for item in placed["items"]] == [12]
    assert placed["approval_evidence"]["stages"] == ["high", "normal"]
    assert approval_violations(placed, "order_0") == []
    assert owner.lines() == [] and len(owner.orders()) == 1


def test_c4f_postgres_open_requests_stay_in_their_own_conversation(
    monkeypatch: pytest.MonkeyPatch, client: TestClient, genie_mcp_url: str
) -> None:
    settings = client.app.dependency_overrides[get_settings]()
    monkeypatch.setattr(settings, "genie_mcp_url", genie_mcp_url)
    provider = _MisreadingProvider(monkeypatch)
    first, second = _GenieBrowser(client, provider), _GenieBrowser(client, provider)
    first.turn("make it two", operation="set_quantity")
    second.turn("make it five", operation="set_quantity")

    # A stranger cannot answer in someone else's conversation.
    stranger = client.post(
        f"/api/genie/threads/{first.thread}/turn",
        headers=second.headers,
        json={"text": "Medu Vada (Large)", "request_id": f"c4f-{uuid.uuid4()}"},
    )
    assert stranger.status_code in {403, 404}
    # The same user's other conversation knows nothing about the question either.
    elsewhere = client.post("/api/genie/threads", headers=first.headers).json()["thread_id"]
    asked_in, first.thread = first.thread, elsewhere
    first.turn("Medu Vada (Large)", operation="search", query="Medu Vada (Large)")
    assert first.lines() == [] and second.lines() == []

    first.thread = asked_in
    second.turn("Medu Vada (Large)", operation="search", query="Medu Vada (Large)")
    first.turn("Medu Vada (Large)", operation="search", query="Medu Vada (Large)")
    assert first.lines() == [("Medu Vada (Large)", 2)]
    assert second.lines() == [("Medu Vada (Large)", 5)]


def test_c4f_postgres_retries_and_failures_neither_lose_nor_double_the_request(
    monkeypatch: pytest.MonkeyPatch, client: TestClient, genie_mcp_url: str
) -> None:
    settings = client.app.dependency_overrides[get_settings]()
    monkeypatch.setattr(settings, "genie_mcp_url", genie_mcp_url)
    owner = _GenieBrowser(client, _MisreadingProvider(monkeypatch))
    owner.turn("make it two", operation="set_quantity")
    # An invalid model answer fails the turn. The question is still open afterwards.
    assert "recoverable_error" in owner.turn("Medu Vada (Large)", operation="nonsense")
    assert owner.lines() == []

    owner.provider.answer = {"operation": "add", "query": "Medu Vada (Large)"}
    body = {"text": "Medu Vada (Large)", "request_id": f"c4f-{uuid.uuid4()}"}
    url = f"/api/genie/threads/{owner.thread}/turn"
    for _ in range(2):
        assert client.post(url, headers=owner.headers, json=body).status_code == 200
        assert owner.lines() == [("Medu Vada (Large)", 2)]
    owner.turn("make it two", operation="set_quantity")
    assert owner.lines() == [("Medu Vada (Large)", 2)]


def test_c4f_postgres_a_restaurant_name_is_not_the_dish(
    monkeypatch: pytest.MonkeyPatch, client: TestClient, genie_mcp_url: str
) -> None:
    settings = client.app.dependency_overrides[get_settings]()
    monkeypatch.setattr(settings, "genie_mcp_url", genie_mcp_url)
    owner = _GenieBrowser(client, _MisreadingProvider(monkeypatch))
    # "Dosa Darbar" also sells dishes that are not dosas.
    reply = owner.turn("show me 5 dosa options", query="dosa")
    [names] = [
        [row["name"] for row in event["data"]["items"]]
        for line in reply.splitlines()
        if line.startswith("data:") and (event := json.loads(line[5:]))["kind"] == "assistant_recommendation"
    ]
    assert len(names) == 5 and all("Dosa" in name for name in names), names
    owner.turn("order two dosas", operation="add", query="dosas", quantity=2)
    [(name, quantity)] = owner.lines()
    assert "Dosa" in name and quantity == 2
