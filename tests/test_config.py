import pytest
from pydantic import SecretStr, ValidationError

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
