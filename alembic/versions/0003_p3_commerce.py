"""P3 commerce approvals and challenge bindings."""

from alembic import op

revision = "0003_p3_commerce"
down_revision = "0002_p21_hardening"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE twiggy.action_challenges
            ADD COLUMN IF NOT EXISTS confirmation_digest VARCHAR(64),
            ADD COLUMN IF NOT EXISTS channel VARCHAR(16) NOT NULL DEFAULT 'member',
            ADD COLUMN IF NOT EXISTS session_binding VARCHAR(64),
            ADD COLUMN IF NOT EXISTS proposed_limit INTEGER,
            ADD COLUMN IF NOT EXISTS normalized_patch JSON;
        CREATE TABLE IF NOT EXISTS twiggy.approval_actions (
            id UUID NOT NULL PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES twiggy.users(id) ON DELETE CASCADE,
            confirmation_digest VARCHAR(64),
            cart_id UUID NOT NULL,
            cart_version INTEGER NOT NULL,
            kind VARCHAR(32) NOT NULL,
            approved_limit INTEGER,
            source VARCHAR(24) NOT NULL,
            action_nonce_digest VARCHAR(64) NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL,
            CONSTRAINT uq_approval_actions_nonce UNIQUE(action_nonce_digest),
            CONSTRAINT uq_approval_actions_confirmation_kind UNIQUE(confirmation_digest, kind),
            CONSTRAINT fk_approval_actions_confirmation_owner FOREIGN KEY(user_id, confirmation_digest)
                REFERENCES twiggy.confirmations(user_id, id_digest),
            CONSTRAINT fk_approval_actions_cart_owner FOREIGN KEY(cart_id, user_id)
                REFERENCES twiggy.carts(id, user_id),
            CONSTRAINT ck_approval_actions_kind CHECK(kind IN ('normal','high','default_override','constraint_revision')),
            CONSTRAINT ck_approval_actions_source CHECK(source IN ('web_action','external_assertion')),
            CONSTRAINT ck_approval_actions_cart_version CHECK(cart_version >= 1)
        );
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS twiggy.approval_actions")
    op.execute(
        """
        ALTER TABLE twiggy.action_challenges
            DROP COLUMN IF EXISTS normalized_patch,
            DROP COLUMN IF EXISTS proposed_limit,
            DROP COLUMN IF EXISTS session_binding,
            DROP COLUMN IF EXISTS channel,
            DROP COLUMN IF EXISTS confirmation_digest
        """
    )
