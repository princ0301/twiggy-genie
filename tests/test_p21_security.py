from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.api import create_app
from backend.auth import decode_token
from backend.config import Settings
from backend.test_database_guard import validate_disposable_test_database


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "app_env": "development",
        "database_url": "postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy_dev",
        "pgsslmode": "disable",
        "allowed_origins": ["http://localhost:3000"],
        "eval_max_body_bytes": 512,
        "auth_max_body_bytes": 512,
    }
    values.update(overrides)
    return Settings(**values)


def test_body_limit_rejects_before_json_parsing() -> None:
    client = TestClient(create_app(_settings()))
    response = client.post("/api/eval/token", content=b"{" + b"x" * 600, headers={"content-type": "application/json"})
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "BODY_TOO_LARGE"


def test_validation_errors_do_not_echo_sensitive_values() -> None:
    client = TestClient(create_app(_settings(auth_max_body_bytes=2048)))
    response = client.post(
        "/api/auth/signup",
        json={"email": "bad", "password": "very-secret-value", "profile": {}},
    )
    assert response.status_code == 422
    assert "very-secret-value" not in response.text


def test_profile_address_contract_is_a_json_body() -> None:
    schema = create_app(_settings()).openapi()
    operation = schema["paths"]["/api/profile/address"]["put"]
    assert "requestBody" in operation
    component = schema["components"]["schemas"]["AddressSelectionRequest"]
    assert {"address_id", "expected_version"} <= set(component["properties"])


def test_wrong_audience_and_scope_are_rejected_before_database_lookup() -> None:
    settings = _settings(jwt_signing_key="x" * 48)
    now = datetime.now(UTC)
    claims = {
        "iss": settings.jwt_issuer,
        "aud": "wrong-audience",
        "sub": "00000000-0000-0000-0000-000000000001",
        "sid": "00000000-0000-0000-0000-000000000002",
        "jti": "jti",
        "iat": now,
        "exp": now + timedelta(minutes=5),
        "scope": "api",
        "channel": "member",
    }
    token = jwt.encode(claims, settings.jwt_signing_key.get_secret_value(), algorithm="HS256")
    with pytest.raises(HTTPException):
        decode_token(token, Session(), audience=settings.jwt_audience, settings=settings)


def test_destructive_guard_rejects_remote_database() -> None:
    settings = Settings(
        app_env="test",
        database_url="postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy_dev",
        test_database_url="postgresql+psycopg://twiggy_test:secret@db.example/twiggy_test",
    )
    with pytest.raises(RuntimeError, match="remote database"):
        validate_disposable_test_database(settings)


def test_production_rejects_wildcard_origin_and_shared_audience() -> None:
    with pytest.raises(ValueError, match="wildcard origins"):
        Settings(
            app_env="production",
            database_url="postgresql+psycopg://runtime@db.example/postgres",
            jwt_signing_key="x" * 48,
            allowed_origins=["*"],
            pgsslmode="verify-full",
            pgsslrootcert="/run/secrets/ca.crt",
            cookie_secure=True,
        )
