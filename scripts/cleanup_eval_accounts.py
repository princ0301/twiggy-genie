"""Delete only expired evaluation accounts after explicit confirmation."""

import argparse

from backend.db import SessionLocal
from backend.service import cleanup_expired_eval_accounts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm", action="store_true", help="confirm deletion of expired eval accounts")
    parser.add_argument("--batch-size", type=int, default=100)
    args = parser.parse_args()
    if not args.confirm:
        parser.error("refusing cleanup without --confirm")
    with SessionLocal() as session:
        print(f"deleted_eval_accounts={cleanup_expired_eval_accounts(session, batch_size=args.batch_size)}")


if __name__ == "__main__":
    main()
