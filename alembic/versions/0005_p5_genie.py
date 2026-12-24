"""P5 persisted delegated-agent browser approvals."""

from alembic import op

revision = "0005_p5_genie"
down_revision = "0004_p31_integrity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS twiggy.genie_approvals (
            id UUID NOT NULL PRIMARY KEY,
            user_id UUID NOT NULL,
            confirmation_digest VARCHAR(64) NOT NULL,
            cart_id UUID NOT NULL,
            cart_version INTEGER NOT NULL,
            profile_version INTEGER NOT NULL,
            address_id UUID NOT NULL,
            address_version INTEGER NOT NULL,
            stage VARCHAR(16) NOT NULL,
            browser_session_id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL,
            CONSTRAINT uq_genie_approvals_confirmation_stage UNIQUE (confirmation_digest, stage),
            CONSTRAINT ck_genie_approvals_stage CHECK (stage in ('normal', 'high')),
            CONSTRAINT fk_genie_approvals_user FOREIGN KEY(user_id)
                REFERENCES twiggy.users (id) ON DELETE CASCADE,
            CONSTRAINT fk_genie_approvals_confirmation_owner FOREIGN KEY(confirmation_digest, user_id)
                REFERENCES twiggy.confirmations (id_digest, user_id) ON DELETE CASCADE,
            CONSTRAINT fk_genie_approvals_cart_owner FOREIGN KEY(cart_id, user_id)
                REFERENCES twiggy.carts (id, user_id),
            CONSTRAINT fk_genie_approvals_address_owner FOREIGN KEY(user_id, address_id)
                REFERENCES twiggy.addresses (user_id, id)
        );
        CREATE INDEX IF NOT EXISTS ix_genie_approvals_user_created
            ON twiggy.genie_approvals (user_id, created_at);
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS twiggy.genie_approvals")
