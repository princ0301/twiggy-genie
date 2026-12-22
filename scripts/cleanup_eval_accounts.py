"""Delete only expired evaluation accounts after explicit confirmation."""

import argparse

from sqlalchemy.orm import sessionmaker

from backend.config import get_settings
from backend.db import build_engine
from backend.service import cleanup_expired_eval_accounts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm", action="store_true", help="confirm deletion of expired eval accounts")
    parser.add_argument("--batch-size", type=int, default=100)
    parser.add_argument("--dry-run", action="store_true", help="report eligibility without deleting")
    args = parser.parse_args()
    if not args.confirm and not args.dry_run:
        parser.error("refusing cleanup without --confirm")
    settings = get_settings()
    if not settings.retention_database_url:
        parser.error("RETENTION_DATABASE_URL must be configured for cleanup")
    retention_settings = settings.model_copy(update={"database_url": settings.retention_database_url})
    engine = build_engine(retention_settings)
    try:
        with sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)() as session:
            if args.dry_run:
                from datetime import UTC, datetime

                from sqlalchemy import func, select

                from backend.models import User

                count = session.scalar(
                    select(func.count()).select_from(User).where(
                        User.kind == "eval", User.expires_at < datetime.now(UTC)
                    )
                )
                print(f"eligible_eval_accounts={count or 0}")
            else:
                print(f"deleted_eval_accounts={cleanup_expired_eval_accounts(session, batch_size=args.batch_size)}")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
