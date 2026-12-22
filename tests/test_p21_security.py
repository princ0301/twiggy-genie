from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.api import create_app
from backend.auth import decode_token
from backend.config import Settings
from backend.test_database_guard import open_disposable_test_engine, validate_disposable_test_database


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


@pytest.mark.asyncio
async def test_body_limit_rejects_chunked_stream_before_allocation() -> None:
    app = create_app(_settings())
    messages = iter(
        [
            {"type": "http.request", "body": b"{" + b"x" * 300, "more_body": True},
            {"type": "http.request", "body": b"y" * 300, "more_body": False},
        ]
    )
    sent: list[dict[str, object]] = []

    async def receive() -> dict[str, object]:
        return next(messages)

    async def send(message: dict[str, object]) -> None:
        sent.append(message)

    await app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/eval/token",
            "raw_path": b"/api/eval/token",
            "query_string": b"",
            "headers": [(b"content-type", b"application/json")],
            "client": ("127.0.0.1", 1234),
            "server": ("testserver", 80),
        },
        receive,
        send,
    )
    assert sent[0]["status"] == 413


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


def test_openapi_documents_standard_error_envelopes() -> None:
    schema = create_app(_settings()).openapi()
    for operation in schema["paths"].values():
        for method in operation.values():
            if isinstance(method, dict) and "responses" in method:
                assert {"401", "403", "409", "413", "422", "429"} <= set(method["responses"])
                assert method["responses"]["422"]["content"]["application/json"]["schema"]["$ref"].endswith(
                    "ProblemResponse"
                )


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


def test_destructive_guard_rejects_before_engine_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    called = False

    def forbidden_engine(*args: object, **kwargs: object) -> object:
        nonlocal called
        called = True
        raise AssertionError("unsafe DSN reached create_engine")

    monkeypatch.setattr("backend.test_database_guard.create_engine", forbidden_engine)
    with pytest.raises(RuntimeError, match="remote database"):
        open_disposable_test_engine(
            "postgresql+psycopg://twiggy_test:secret@supabase.example/twiggy_test",
            "postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy_dev",
        )
    assert called is False


@pytest.mark.parametrize(
    "unsafe_dsn",
    [
        "postgresql+psycopg://twiggy_test:secret@localhost:5432/twiggy_test?host=remote.example",
        "postgresql+psycopg://twiggy_test:secret@localhost:5432/twiggy_test?user=postgres",
        "postgresql+psycopg://twiggy_test:secret@localhost:5432/twiggy_test?dbname=twiggy_dev",
    ],
)
def test_destructive_guard_rejects_dsn_identity_overrides_before_connect(
    monkeypatch: pytest.MonkeyPatch, unsafe_dsn: str
) -> None:
    called = False

    def forbidden_engine(*args: object, **kwargs: object) -> object:
        nonlocal called
        called = True
        raise AssertionError("identity override reached create_engine")

    monkeypatch.setattr("backend.test_database_guard.create_engine", forbidden_engine)
    with pytest.raises(RuntimeError, match="DSN query parameters"):
        open_disposable_test_engine(
            unsafe_dsn,
            "postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy_dev",
        )
    assert called is False


def test_destructive_guard_rejects_database_identity_query_override() -> None:
    with pytest.raises(RuntimeError, match="connection identity overrides"):
        validate_disposable_test_database(
            Settings(
                app_env="test",
                database_url="postgresql+psycopg://twiggy:dev@localhost:5432/twiggy_dev?dbname=twiggy_test",
                test_database_url="postgresql+psycopg://twiggy_test:test@localhost:5432/twiggy_test",
            )
        )


def test_http_exception_uses_problem_envelope_and_preserves_headers() -> None:
    app = create_app(_settings())

    @app.get("/_test/http-exception")
    def raise_http_exception() -> None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer", "Retry-After": "30"},
        )

    response = TestClient(app).get("/_test/http-exception")
    assert response.status_code == 401
    assert response.json() == {
        "error": {
            "code": "UNAUTHENTICATED",
            "message": "Authentication required",
            "details": {},
        }
    }
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.headers["retry-after"] == "30"


def test_destructive_guard_rejects_same_database_with_different_credentials() -> None:
    with pytest.raises(RuntimeError, match="must not equal"):
        validate_disposable_test_database(
            Settings(
                app_env="test",
                database_url="postgresql+psycopg://twiggy:dev@localhost:5432/twiggy_test",
                test_database_url="postgresql+psycopg://twiggy_test:test@localhost:5432/twiggy_test",
            )
        )


def test_trusted_proxy_rejects_malformed_and_ambiguous_forwarded_ips() -> None:
    from starlette.requests import Request

    from backend.api import _client_ip

    def request(peer: str, forwarded: str) -> Request:
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [(b"x-forwarded-for", forwarded.encode())],
            "client": (peer, 1234),
        }
        return Request(scope)

    settings = _settings(trusted_proxy_cidrs=["10.0.0.0/8"])
    assert _client_ip(request("10.1.1.1", "203.0.113.4"), settings) == "203.0.113.4"
    assert _client_ip(request("10.1.1.1", "not-an-ip"), settings) == "10.1.1.1"
    assert _client_ip(request("10.1.1.1", "198.51.100.9, 203.0.113.4"), settings) == "10.1.1.1"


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
