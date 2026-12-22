"""P3.1 durable confirmation handles and immutable delivery timing."""

from alembic import op

revision = "0004_p31_integrity"
down_revision = "0003_p3_commerce"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE twiggy.confirmations
            ADD COLUMN IF NOT EXISTS handle_ciphertext VARCHAR(1024),
            ADD COLUMN IF NOT EXISTS high_ack_ciphertext VARCHAR(1024);
        ALTER TABLE twiggy.orders
            ADD COLUMN IF NOT EXISTS prep_minutes_snapshot INTEGER NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS travel_minutes_snapshot INTEGER NOT NULL DEFAULT 0;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE twiggy.orders
            DROP COLUMN IF EXISTS travel_minutes_snapshot,
            DROP COLUMN IF EXISTS prep_minutes_snapshot;
        ALTER TABLE twiggy.confirmations
            DROP COLUMN IF EXISTS high_ack_ciphertext,
            DROP COLUMN IF EXISTS handle_ciphertext;
        """
    )
