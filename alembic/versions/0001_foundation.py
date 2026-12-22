"""create foundation schema

Revision ID: 0001_foundation
Revises:
"""

from alembic import op

from backend.models import Base, SCHEMA

revision = "0001_foundation"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind, checkfirst=True)
    op.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
