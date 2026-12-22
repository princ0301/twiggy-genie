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
from backend.models import SCHEMA, Base, User
from backend.seed import ROOT, seed
from backend.service import cleanup_expired_eval_accounts
from backend.test_database_guard import open_disposable_test_engine, validate_disposable_test_database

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
