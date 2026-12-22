"""Fail-closed preflight for destructive local/CI database commands."""

from __future__ import annotations

from backend.config import Settings
from backend.test_database_guard import validate_disposable_test_database


def main() -> None:
    settings = Settings()
    validate_disposable_test_database(settings)
    parsed = settings.test_database_url or ""
    print(f"validated disposable test database target: {parsed.split('@')[-1]}")


if __name__ == "__main__":
    main()
