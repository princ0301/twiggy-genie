import pytest
from fastapi import Response
from pydantic import SecretStr, ValidationError

from backend.api import _set_session_cookies
from backend.config import Settings


def test_production_requires_verified_tls_and_secret() -> None:
    with pytest.raises(ValidationError):
        Settings(app_env="production")


def test_production_accepts_explicit_security_configuration() -> None:
    signing_key = SecretStr("a" * 48)
    security = {"jwt_" + "signing_key": signing_key}
    settings = Settings(
        app_env="production",
        database_url="postgresql+psycopg://runtime@supabase.example/postgres",
        pgsslmode="verify-full",
        pgsslrootcert="/run/secrets/supabase-ca.crt",
        allowed_origins=["https://example.test"],
        cookie_secure=True,
        confirmation_encryption_key=SecretStr("b" * 48),
        **security,
    )
    assert settings.app_env == "production"


def test_session_cookies_include_rotating_refresh_and_long_lived_csrf() -> None:
    settings = Settings(app_env="development", pgsslmode="disable", refresh_token_minutes=120)
    response = Response()
    _set_session_cookies(response, "access-placeholder", "refresh-placeholder", settings)
    cookies = [value.decode() for key, value in response.raw_headers if key == b"set-cookie"]
    refresh = next(cookie for cookie in cookies if cookie.startswith("twiggy_refresh="))
    csrf = next(cookie for cookie in cookies if cookie.startswith("twiggy_csrf="))
    assert "Max-Age=7200" in refresh and "HttpOnly" in refresh and "SameSite=lax" in refresh
    assert "Max-Age=7200" in csrf and "HttpOnly" not in csrf
