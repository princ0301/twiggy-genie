"""Persist Genie turn reservations and execution outcomes."""

from alembic import op

revision = "0006_p51_durable_turns"
down_revision = "0005_p5_genie"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE twiggy.turns
            ADD COLUMN IF NOT EXISTS request_id VARCHAR(128),
            ADD COLUMN IF NOT EXISTS request_digest VARCHAR(64),
            ADD COLUMN IF NOT EXISTS execution_status VARCHAR(24) NOT NULL DEFAULT 'completed',
            ADD COLUMN IF NOT EXISTS started_at TIMESTAMP WITH TIME ZONE,
            ADD COLUMN IF NOT EXISTS completed_at TIMESTAMP WITH TIME ZONE,
            ADD COLUMN IF NOT EXISTS failure_code VARCHAR(64);
        UPDATE twiggy.turns
           SET request_id = COALESCE(request_id, sanitized_context->>'request_id'),
               execution_status = COALESCE(execution_status, 'completed'),
               completed_at = COALESCE(completed_at, created_at)
         WHERE request_id IS NULL OR completed_at IS NULL;
        CREATE UNIQUE INDEX IF NOT EXISTS uq_turns_request_id
            ON twiggy.turns (conversation_id, request_id)
            WHERE request_id IS NOT NULL;
        ALTER TABLE twiggy.turns
            DROP CONSTRAINT IF EXISTS ck_turns_execution_status;
        ALTER TABLE twiggy.turns
            ADD CONSTRAINT ck_turns_execution_status
            CHECK (execution_status IN ('in_progress', 'completed', 'failed', 'interrupted'));
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS twiggy.uq_turns_request_id;
        ALTER TABLE twiggy.turns
            DROP CONSTRAINT IF EXISTS ck_turns_execution_status,
            DROP COLUMN IF EXISTS failure_code,
            DROP COLUMN IF EXISTS completed_at,
            DROP COLUMN IF EXISTS started_at,
            DROP COLUMN IF EXISTS execution_status,
            DROP COLUMN IF EXISTS request_digest,
            DROP COLUMN IF EXISTS request_id;
        """
    )
