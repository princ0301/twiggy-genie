"""Persist a unique execution generation for every Genie turn attempt."""

from alembic import op

revision = "0007_p522_execution_fencing"
down_revision = "0006_p51_durable_turns"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE twiggy.turns
            ADD COLUMN IF NOT EXISTS execution_generation UUID;
        ALTER TABLE twiggy.auth_sessions
            ADD COLUMN IF NOT EXISTS execution_thread_id UUID,
            ADD COLUMN IF NOT EXISTS execution_generation UUID;
        CREATE INDEX IF NOT EXISTS ix_turns_execution_generation
            ON twiggy.turns (conversation_id, execution_generation)
            WHERE execution_generation IS NOT NULL;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS twiggy.ix_turns_execution_generation;
        ALTER TABLE twiggy.turns DROP COLUMN IF EXISTS execution_generation;
        ALTER TABLE twiggy.auth_sessions
            DROP COLUMN IF EXISTS execution_thread_id,
            DROP COLUMN IF EXISTS execution_generation;
        """
    )
