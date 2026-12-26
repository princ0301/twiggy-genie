"""p9 structured delivery addresses with city-level estimates."""

from alembic import op

revision = "0009_p9_structured_addresses"
down_revision = "0008_p8_genie_approval_grants"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for column, definition in (
        ("recipient_name", "VARCHAR(120)"),
        ("mobile_number", "VARCHAR(15)"),
        ("house_flat_number", "VARCHAR(80)"),
        ("building_society_name", "VARCHAR(160)"),
        ("street_locality", "VARCHAR(200)"),
        ("landmark", "VARCHAR(160)"),
        ("state", "VARCHAR(80)"),
        ("postal_code", "VARCHAR(6)"),
    ):
        op.execute(f"ALTER TABLE twiggy.addresses ADD COLUMN IF NOT EXISTS {column} {definition}")


def downgrade() -> None:
    for column in ("postal_code", "state", "landmark", "street_locality", "building_society_name", "house_flat_number", "mobile_number", "recipient_name"):
        op.execute(f"ALTER TABLE twiggy.addresses DROP COLUMN IF EXISTS {column}")
