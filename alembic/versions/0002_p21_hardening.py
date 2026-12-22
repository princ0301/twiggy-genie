"""Forward-compatible P2.1 hardening for databases already at 0001."""

from alembic import op

revision = "0002_p21_hardening"
down_revision = "0001_foundation"
branch_labels = None
depends_on = None


def _constraint(table: str, name: str, definition: str) -> str:
    return f"""
    DO $$ BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint c
            JOIN pg_class t ON t.oid = c.conrelid
            JOIN pg_namespace n ON n.oid = t.relnamespace
            WHERE c.conname = '{name}' AND n.nspname = 'twiggy' AND t.relname = '{table}'
        ) THEN
            ALTER TABLE twiggy.{table} ADD CONSTRAINT {name} {definition};
        END IF;
    END $$;
    """


def upgrade() -> None:
    op.execute("ALTER TABLE twiggy.auth_sessions ADD COLUMN IF NOT EXISTS audience VARCHAR(128)")
    op.execute("UPDATE twiggy.auth_sessions SET audience = 'twiggy-api' WHERE audience IS NULL")
    op.execute("ALTER TABLE twiggy.auth_sessions ALTER COLUMN audience SET NOT NULL")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS twiggy.rate_limit_buckets (
            bucket_key VARCHAR(320) NOT NULL PRIMARY KEY,
            window_start TIMESTAMP WITH TIME ZONE NOT NULL,
            count INTEGER NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_rate_limit_buckets_updated ON twiggy.rate_limit_buckets (updated_at);
        """
    )
    for table, name, definition in (
        ("addresses", "ck_addresses_version", "CHECK (version >= 1)"),
        ("carts", "ck_carts_override", "CHECK (default_override_limit is null or default_override_limit >= 0)"),
        ("auth_sessions", "uq_auth_sessions_owner_id", "UNIQUE (id, user_id)"),
        ("auth_sessions", "ck_auth_sessions_channel", "CHECK (channel in ('member', 'external', 'eval', 'genie'))"),
        ("auth_sessions", "ck_auth_sessions_scopes", "CHECK (length(scopes) > 0)"),
        ("auth_sessions", "ck_auth_sessions_expiry", "CHECK (expires_at > created_at)"),
        ("auth_sessions", "fk_auth_sessions_parent_owner", "FOREIGN KEY(parent_session_id, user_id) REFERENCES twiggy.auth_sessions (id, user_id)"),
        ("confirmations", "fk_confirmations_address_owner", "FOREIGN KEY(user_id, address_id) REFERENCES twiggy.addresses (user_id, id)"),
        ("orders", "uq_orders_owner_id", "UNIQUE (id, user_id)"),
        ("orders", "fk_orders_restaurant", "FOREIGN KEY(restaurant_id) REFERENCES twiggy.restaurants (id) ON DELETE RESTRICT"),
        ("status_events", "ck_status_events_status", "CHECK (status in ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED'))"),
        ("status_events", "ck_status_events_seq", "CHECK (seq >= 1)"),
        ("conversations", "ck_conversations_version", "CHECK (version >= 1)"),
        ("turns", "ck_turns_sequence", "CHECK (sequence >= 1)"),
        ("preference_memory", "fk_preference_memory_order_owner", "FOREIGN KEY(source_order_id, user_id) REFERENCES twiggy.orders (id, user_id)"),
        ("preference_memory", "ck_preference_memory_quantity", "CHECK (delivered_quantity > 0)"),
        ("action_challenges", "fk_action_challenges_cart_owner", "FOREIGN KEY(cart_id, user_id) REFERENCES twiggy.carts (id, user_id)"),
        ("action_challenges", "ck_action_challenges_cart_version", "CHECK (cart_version >= 1)"),
    ):
        op.execute(_constraint(table, name, definition))


def downgrade() -> None:
    for table, name in (
        ("turns", "ck_turns_sequence"),
        ("conversations", "ck_conversations_version"),
        ("status_events", "ck_status_events_seq"),
        ("status_events", "ck_status_events_status"),
        ("preference_memory", "ck_preference_memory_quantity"),
        ("preference_memory", "fk_preference_memory_order_owner"),
        ("action_challenges", "ck_action_challenges_cart_version"),
        ("action_challenges", "fk_action_challenges_cart_owner"),
        ("orders", "fk_orders_restaurant"),
        ("orders", "uq_orders_owner_id"),
        ("confirmations", "fk_confirmations_address_owner"),
        ("auth_sessions", "fk_auth_sessions_parent_owner"),
        ("auth_sessions", "ck_auth_sessions_expiry"),
        ("auth_sessions", "ck_auth_sessions_scopes"),
        ("auth_sessions", "ck_auth_sessions_channel"),
        ("auth_sessions", "uq_auth_sessions_owner_id"),
        ("carts", "ck_carts_override"),
        ("addresses", "ck_addresses_version"),
    ):
        op.execute(f"ALTER TABLE twiggy.{table} DROP CONSTRAINT IF EXISTS {name}")
    op.execute("ALTER TABLE twiggy.auth_sessions DROP CONSTRAINT IF EXISTS auth_sessions_parent_session_id_user_id_fkey")
    op.execute("ALTER TABLE twiggy.auth_sessions DROP COLUMN IF EXISTS audience")
    op.execute("DROP TABLE IF EXISTS twiggy.rate_limit_buckets")
