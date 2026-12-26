"""Grant runtime access to persisted Genie browser approvals."""

from alembic import op

revision = "0008_p8_genie_approval_grants"
down_revision = "0007_p522_execution_fencing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE "
        "ON TABLE twiggy.genie_approvals TO twiggy_runtime"
    )


def downgrade() -> None:
    op.execute("REVOKE ALL PRIVILEGES ON TABLE twiggy.genie_approvals FROM twiggy_runtime")
