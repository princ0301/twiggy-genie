"""Validated environment configuration.

Only placeholders belong in version control. Production secrets are injected by
the deployment secret manager and are rejected when mandatory settings are
missing or insecure.
"""

from __future__ import annotations

import ipaddress
import secrets
from functools import lru_cache
from urllib.parse import urlsplit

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
    retention_database_url: str | None = Field(default=None, alias="RETENTION_DATABASE_URL")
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
    refresh_token_minutes: int = Field(default=10080, ge=60, le=43200, alias="REFRESH_TOKEN_MINUTES")
    eval_token_minutes: int = Field(default=120, ge=5, le=1440, alias="EVAL_TOKEN_MINUTES")
    eval_retention_days: int = Field(default=7, ge=1, le=30, alias="EVAL_RETENTION_DAYS")
    session_cookie_name: str = Field(default="twiggy_session", alias="SESSION_COOKIE_NAME")
    refresh_cookie_name: str = Field(default="twiggy_refresh", alias="REFRESH_COOKIE_NAME")
    csrf_cookie_name: str = Field(default="twiggy_csrf", alias="CSRF_COOKIE_NAME")
    csrf_header_name: str = Field(default="X-CSRF-Token", alias="CSRF_HEADER_NAME")
    cookie_secure: bool = Field(default=False, alias="COOKIE_SECURE")
    allowed_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"], alias="ALLOWED_ORIGINS")
    mcp_allowed_hosts: list[str] = Field(
        default_factory=lambda: ["localhost", "localhost:*", "127.0.0.1", "127.0.0.1:*", "[::1]", "[::1]:*"],
        alias="MCP_ALLOWED_HOSTS",
    )

    eval_rate_limit_per_minute: int = Field(default=120, ge=1, alias="EVAL_RATE_LIMIT_PER_MINUTE")
    eval_global_rate_limit_per_minute: int = Field(default=600, ge=1, alias="EVAL_GLOBAL_RATE_LIMIT_PER_MINUTE")
    auth_rate_limit_per_minute: int = Field(default=30, ge=1, alias="AUTH_RATE_LIMIT_PER_MINUTE")
    eval_max_body_bytes: int = Field(default=8192, ge=512, le=65536, alias="EVAL_MAX_BODY_BYTES")
    eval_user_max_orders: int = Field(default=100, ge=1, alias="EVAL_USER_MAX_ORDERS")
    eval_user_max_lines: int = Field(default=100, ge=1, alias="EVAL_USER_MAX_LINES")
    auth_max_body_bytes: int = Field(default=32768, ge=512, le=262144, alias="AUTH_MAX_BODY_BYTES")
    trusted_proxy_cidrs: list[str] = Field(default_factory=list, alias="TRUSTED_PROXY_CIDRS")

    mcp_path: str = Field(default="/mcp", alias="MCP_PATH")
    mcp_stateless: bool = Field(default=True, alias="MCP_STATELESS")
    mcp_sdk_version: str = Field(default="mcp==1.30.0", alias="MCP_SDK_VERSION")
    mcp_cursor_signing_key: SecretStr = Field(
        default_factory=lambda: SecretStr(secrets.token_urlsafe(32)), alias="MCP_CURSOR_SIGNING_KEY"
    )
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    request_log_bodies: bool = Field(default=False, alias="REQUEST_LOG_BODIES")
    confirmation_encryption_key: SecretStr = Field(
        default=SecretStr("development-only-confirmation-key-change-me"), alias="CONFIRMATION_ENCRYPTION_KEY"
    )
    genie_mcp_url: str = Field(default="http://localhost:8000/mcp", alias="GENIE_MCP_URL")
    genie_provider: str = Field(default="deterministic", alias="GENIE_PROVIDER")
    genie_model: str = Field(default="deterministic-v1", alias="GENIE_MODEL")
    genie_api_key: SecretStr | None = Field(default=None, alias="GENIE_API_KEY")
    nvidia_api_key: SecretStr | None = Field(default=None, alias="NVIDIA_API_KEY")
    nvidia_model: str | None = Field(default=None, alias="NVIDIA_MODEL")
    genie_api_base_url: str = Field(default="https://api.openai.com/v1", alias="GENIE_API_BASE_URL")
    genie_request_timeout_seconds: float = Field(default=45.0, ge=1, le=120, alias="GENIE_REQUEST_TIMEOUT_SECONDS")
    genie_provider_max_retries: int = Field(default=1, ge=0, le=3, alias="GENIE_PROVIDER_MAX_RETRIES")
    genie_provider_max_sleep_seconds: float = Field(default=5.0, ge=0, le=30, alias="GENIE_PROVIDER_MAX_SLEEP_SECONDS")

    @field_validator("allowed_origins", mode="before")
    @classmethod
    def parse_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("trusted_proxy_cidrs", mode="before")
    @classmethod
    def parse_proxy_cidrs(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("mcp_allowed_hosts", mode="before")
    @classmethod
    def parse_mcp_hosts(cls, value: object) -> object:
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

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, value: str) -> str:
        value = value.upper().strip()
        if value not in {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"}:
            raise ValueError("LOG_LEVEL is invalid")
        return value

    @field_validator("pgsslmode")
    @classmethod
    def validate_sslmode(cls, value: str) -> str:
        value = value.lower().strip()
        if value not in {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}:
            raise ValueError("PGSSLMODE is invalid")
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
        if self.db_schema != "twiggy":
            raise ValueError("DB_SCHEMA is fixed to the private twiggy schema")
        if self.mcp_path != "/mcp":
            raise ValueError("MCP_PATH is fixed to /mcp")
        if self.mcp_stateless is not True:
            raise ValueError("MCP_STATELESS must remain true")
        if self.mcp_sdk_version not in {"mcp==1.30.0", "1.30.0"}:
            raise ValueError("MCP_SDK_VERSION must remain 1.30.0")
        if self.jwt_audience == self.jwt_mcp_audience:
            raise ValueError("API and MCP audiences must be distinct")
        if any(origin == "*" or "*" in origin for origin in self.allowed_origins):
            raise ValueError("wildcard origins are not allowed")
        if not self.mcp_allowed_hosts or any(
            "/" in host or "*" == host or "://" in host for host in self.mcp_allowed_hosts
        ):
            raise ValueError("MCP_ALLOWED_HOSTS must contain explicit host patterns")
        for cidr in self.trusted_proxy_cidrs:
            try:
                ipaddress.ip_network(cidr, strict=False)
            except ValueError as exc:
                raise ValueError("TRUSTED_PROXY_CIDRS contains an invalid network") from exc
        if self.app_env in {"staging", "production"}:
            if not self.allowed_origins or any(urlsplit(origin).scheme != "https" for origin in self.allowed_origins):
                raise ValueError("staging and production require explicit HTTPS origins")
            if self.request_log_bodies:
                raise ValueError("REQUEST_LOG_BODIES must be false outside development")
            if self.pgsslmode != "verify-full" or not self.pgsslrootcert:
                raise ValueError("staging and production require PGSSLMODE=verify-full and PGSSLROOTCERT")
            if self.cookie_secure is not True:
                raise ValueError("staging and production require COOKIE_SECURE=true")
        if self.app_env == "production":
            if self.database_url == "postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy_dev":
                raise ValueError("DATABASE_URL must be supplied in production")
            if self.jwt_signing_key.get_secret_value() == "development-only-change-me":
                raise ValueError("JWT_SIGNING_KEY must be supplied in production")
            if len(self.jwt_signing_key.get_secret_value()) < 32:
                raise ValueError("JWT_SIGNING_KEY must contain at least 32 characters in production")
            if self.jwt_algorithm != "HS256":
                raise ValueError("JWT_ALGORITHM must remain HS256 for the pinned verifier")
            if not self.allowed_origins:
                raise ValueError("production requires ALLOWED_ORIGINS")
            if not self.mcp_allowed_hosts:
                raise ValueError("production requires MCP_ALLOWED_HOSTS")
            if len(self.mcp_cursor_signing_key.get_secret_value()) < 32:
                raise ValueError("MCP_CURSOR_SIGNING_KEY must contain at least 32 characters in production")
            if (
                self.confirmation_encryption_key.get_secret_value() == "development-only-confirmation-key-change-me"
                or len(self.confirmation_encryption_key.get_secret_value()) < 32
            ):
                raise ValueError("CONFIRMATION_ENCRYPTION_KEY must contain at least 32 characters in production")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
