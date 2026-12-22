"""Validated environment configuration.

Only placeholders belong in version control. Production secrets are injected by
the deployment secret manager and are rejected when mandatory settings are
missing or insecure.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        enable_decoding=False,
    )

    app_env: str = Field(default="development", alias="APP_ENV")
    app_name: str = Field(default="Twiggy Genie", alias="APP_NAME")
    database_url: str = Field(
        default="postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy_dev", alias="DATABASE_URL"
    )
    worker_database_url: str | None = Field(default=None, alias="WORKER_DATABASE_URL")
    migration_database_url: str | None = Field(default=None, alias="MIGRATION_DATABASE_URL")
    seed_database_url: str | None = Field(default=None, alias="SEED_DATABASE_URL")
    test_database_url: str | None = Field(default=None, alias="TEST_DATABASE_URL")
    db_schema: str = Field(default="twiggy", alias="DB_SCHEMA")
    pgsslmode: str = Field(default="prefer", alias="PGSSLMODE")
    pgsslrootcert: str | None = Field(default=None, alias="PGSSLROOTCERT")
    db_pool_size: int = Field(default=5, ge=0, le=100, alias="DB_POOL_SIZE")
    db_max_overflow: int = Field(default=0, ge=0, le=100, alias="DB_MAX_OVERFLOW")
    db_pool_timeout: int = Field(default=10, ge=1, le=120, alias="DB_POOL_TIMEOUT")

    jwt_signing_key: SecretStr = Field(default=SecretStr("development-only-change-me"), alias="JWT_SIGNING_KEY")
    jwt_algorithm: str = Field(default="HS256", alias="JWT_ALGORITHM")
    jwt_issuer: str = Field(default="twiggy-genie", alias="JWT_ISSUER")
    jwt_audience: str = Field(default="twiggy-api", alias="JWT_AUDIENCE")
    jwt_mcp_audience: str = Field(default="twiggy-mcp", alias="JWT_MCP_AUDIENCE")
    access_token_minutes: int = Field(default=60, ge=5, le=1440, alias="ACCESS_TOKEN_MINUTES")
    eval_token_minutes: int = Field(default=120, ge=5, le=1440, alias="EVAL_TOKEN_MINUTES")
    eval_retention_days: int = Field(default=7, ge=1, le=30, alias="EVAL_RETENTION_DAYS")
    session_cookie_name: str = Field(default="twiggy_session", alias="SESSION_COOKIE_NAME")
    csrf_cookie_name: str = Field(default="twiggy_csrf", alias="CSRF_COOKIE_NAME")
    csrf_header_name: str = Field(default="X-CSRF-Token", alias="CSRF_HEADER_NAME")
    cookie_secure: bool = Field(default=False, alias="COOKIE_SECURE")
    allowed_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"], alias="ALLOWED_ORIGINS")

    eval_rate_limit_per_minute: int = Field(default=120, ge=1, alias="EVAL_RATE_LIMIT_PER_MINUTE")
    eval_global_rate_limit_per_minute: int = Field(default=600, ge=1, alias="EVAL_GLOBAL_RATE_LIMIT_PER_MINUTE")
    auth_rate_limit_per_minute: int = Field(default=30, ge=1, alias="AUTH_RATE_LIMIT_PER_MINUTE")
    eval_max_body_bytes: int = Field(default=8192, ge=512, le=65536, alias="EVAL_MAX_BODY_BYTES")
    eval_user_max_orders: int = Field(default=100, ge=1, alias="EVAL_USER_MAX_ORDERS")
    eval_user_max_lines: int = Field(default=100, ge=1, alias="EVAL_USER_MAX_LINES")

    mcp_path: str = Field(default="/mcp", alias="MCP_PATH")
    mcp_stateless: bool = Field(default=True, alias="MCP_STATELESS")
    mcp_sdk_version: str = Field(default="mcp>=1.13,<2", alias="MCP_SDK_VERSION")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    request_log_bodies: bool = Field(default=False, alias="REQUEST_LOG_BODIES")

    @field_validator("allowed_origins", mode="before")
    @classmethod
    def parse_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("app_env")
    @classmethod
    def normalize_env(cls, value: str) -> str:
        value = value.lower().strip()
        if value not in {"development", "test", "staging", "production"}:
            raise ValueError("APP_ENV must be development, test, staging or production")
        return value

    @model_validator(mode="before")
    @classmethod
    def ignore_placeholder_values(cls, data: object) -> object:
        if isinstance(data, dict):
            cleaned = dict(data)
            for key, value in list(cleaned.items()):
                if isinstance(value, str) and value.startswith("<") and value.endswith(">"):
                    cleaned.pop(key)
            return cleaned
        return data

    @model_validator(mode="after")
    def validate_production_security(self) -> Settings:
        if self.app_env == "production":
            if self.database_url == "postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy_dev":
                raise ValueError("DATABASE_URL must be supplied in production")
            if self.jwt_signing_key.get_secret_value() == "development-only-change-me":
                raise ValueError("JWT_SIGNING_KEY must be supplied in production")
            if len(self.jwt_signing_key.get_secret_value()) < 32:
                raise ValueError("JWT_SIGNING_KEY must contain at least 32 characters in production")
            if self.jwt_algorithm != "HS256":
                raise ValueError("JWT_ALGORITHM must remain HS256 for the pinned verifier")
            if self.pgsslmode != "verify-full" or not self.pgsslrootcert:
                raise ValueError("production requires PGSSLMODE=verify-full and PGSSLROOTCERT")
            if not self.allowed_origins:
                raise ValueError("production requires ALLOWED_ORIGINS")
            if self.cookie_secure is not True:
                raise ValueError("production requires COOKIE_SECURE=true")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
