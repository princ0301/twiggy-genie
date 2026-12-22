"""Create the P2 foundation schema with immutable historical SQL."""

from alembic import op

revision = "0001_foundation"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE SCHEMA IF NOT EXISTS twiggy;
        CREATE TABLE twiggy.users (
            id UUID NOT NULL, kind VARCHAR(16) NOT NULL, email_normalized VARCHAR(320), password_hash TEXT,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL, expires_at TIMESTAMP WITH TIME ZONE,
            disabled_at TIMESTAMP WITH TIME ZONE, PRIMARY KEY (id),
            CONSTRAINT ck_users_kind CHECK (kind in ('member', 'eval')),
            CONSTRAINT ck_users_credentials_by_kind CHECK (
                (kind = 'member' and email_normalized is not null and password_hash is not null)
                or (kind = 'eval' and email_normalized is null and password_hash is null)
            ), UNIQUE (email_normalized)
        );
        CREATE TABLE twiggy.allergens (slug VARCHAR(64) NOT NULL PRIMARY KEY);
        CREATE TABLE twiggy.restaurants (
            id VARCHAR(4) NOT NULL PRIMARY KEY, name VARCHAR(160) NOT NULL, city VARCHAR(64) NOT NULL,
            cuisine VARCHAR(64) NOT NULL, description TEXT NOT NULL, lat NUMERIC(9, 6) NOT NULL,
            lng NUMERIC(9, 6) NOT NULL, rating NUMERIC(2, 1) NOT NULL, open_hours VARCHAR(32) NOT NULL,
            is_open BOOLEAN NOT NULL, price_band INTEGER NOT NULL,
            CONSTRAINT ck_restaurants_rating CHECK (rating between 0 and 5),
            CONSTRAINT ck_restaurants_price_band CHECK (price_band between 1 and 4)
        );
        CREATE INDEX ix_restaurants_city_open_cuisine_rating
            ON twiggy.restaurants (city, is_open, cuisine, rating);
        CREATE TABLE twiggy.rate_limit_buckets (
            bucket_key VARCHAR(320) NOT NULL PRIMARY KEY, window_start TIMESTAMP WITH TIME ZONE NOT NULL,
            count INTEGER NOT NULL, updated_at TIMESTAMP WITH TIME ZONE NOT NULL
        );
        CREATE INDEX ix_rate_limit_buckets_updated ON twiggy.rate_limit_buckets (updated_at);
        CREATE TABLE twiggy.profiles (
            user_id UUID NOT NULL PRIMARY KEY, diet VARCHAR(16) NOT NULL, city VARCHAR(64) NOT NULL,
            default_budget INTEGER, version INTEGER DEFAULT 1 NOT NULL, active_address_id UUID,
            CONSTRAINT ck_profiles_diet CHECK (diet in ('veg', 'jain', 'eggetarian', 'nonveg')),
            CONSTRAINT ck_profiles_budget CHECK (default_budget is null or default_budget >= 0),
            CONSTRAINT ck_profiles_version CHECK (version >= 1),
            FOREIGN KEY(user_id) REFERENCES twiggy.users (id) ON DELETE CASCADE
        );
        CREATE TABLE twiggy.profile_allergens (
            user_id UUID NOT NULL, slug VARCHAR(64) NOT NULL, PRIMARY KEY (user_id, slug),
            FOREIGN KEY(user_id) REFERENCES twiggy.users (id) ON DELETE CASCADE,
            FOREIGN KEY(slug) REFERENCES twiggy.allergens (slug)
        );
        CREATE TABLE twiggy.addresses (
            id UUID NOT NULL PRIMARY KEY, user_id UUID NOT NULL, label VARCHAR(80) NOT NULL,
            address_text TEXT NOT NULL, city VARCHAR(64) NOT NULL, lat NUMERIC(9, 6) NOT NULL,
            lng NUMERIC(9, 6) NOT NULL, source VARCHAR(16) NOT NULL, version INTEGER DEFAULT 1 NOT NULL,
            active BOOLEAN DEFAULT true NOT NULL, CONSTRAINT uq_addresses_owner_id UNIQUE (user_id, id),
            CONSTRAINT ck_addresses_lat CHECK (lat between -90 and 90),
            CONSTRAINT ck_addresses_lng CHECK (lng between -180 and 180),
            CONSTRAINT ck_addresses_source CHECK (source in ('user', 'eval_fixture')),
            CONSTRAINT ck_addresses_version CHECK (version >= 1),
            FOREIGN KEY(user_id) REFERENCES twiggy.users (id) ON DELETE CASCADE
        );
        CREATE TABLE twiggy.dishes (
            id VARCHAR(5) NOT NULL PRIMARY KEY, restaurant_id VARCHAR(4) NOT NULL, name VARCHAR(160) NOT NULL,
            veg_type VARCHAR(16) NOT NULL, jain_friendly BOOLEAN NOT NULL, spice_level INTEGER NOT NULL,
            price INTEGER NOT NULL, prep_minutes INTEGER NOT NULL, rating NUMERIC(2, 1) NOT NULL,
            CONSTRAINT ck_dishes_veg_type CHECK (veg_type in ('veg', 'egg', 'nonveg')),
            CONSTRAINT ck_dishes_spice CHECK (spice_level between 0 and 5),
            CONSTRAINT ck_dishes_price CHECK (price > 0), CONSTRAINT ck_dishes_prep CHECK (prep_minutes > 0),
            CONSTRAINT ck_dishes_rating CHECK (rating between 0 and 5),
            FOREIGN KEY(restaurant_id) REFERENCES twiggy.restaurants (id) ON DELETE RESTRICT,
            CONSTRAINT uq_dishes_restaurant_id UNIQUE (restaurant_id, id)
        );
        CREATE INDEX ix_dishes_restaurant_diet_price ON twiggy.dishes (restaurant_id, veg_type, price);
        CREATE TABLE twiggy.auth_sessions (
            id UUID NOT NULL PRIMARY KEY, user_id UUID NOT NULL, parent_session_id UUID,
            jti_digest VARCHAR(64) NOT NULL, channel VARCHAR(16) NOT NULL, audience VARCHAR(128) NOT NULL,
            scopes VARCHAR(512) NOT NULL, created_at TIMESTAMP WITH TIME ZONE NOT NULL,
            expires_at TIMESTAMP WITH TIME ZONE NOT NULL, revoked_at TIMESTAMP WITH TIME ZONE,
            CONSTRAINT uq_auth_sessions_jti_digest UNIQUE (jti_digest),
            CONSTRAINT uq_auth_sessions_owner_id UNIQUE (id, user_id),
            CONSTRAINT ck_auth_sessions_channel CHECK (channel in ('member', 'external', 'eval', 'genie')),
            CONSTRAINT ck_auth_sessions_scopes CHECK (length(scopes) > 0),
            CONSTRAINT ck_auth_sessions_expiry CHECK (expires_at > created_at),
            CONSTRAINT fk_auth_sessions_parent_owner FOREIGN KEY(parent_session_id, user_id)
                REFERENCES twiggy.auth_sessions (id, user_id),
            FOREIGN KEY(user_id) REFERENCES twiggy.users (id) ON DELETE CASCADE
        );
        CREATE INDEX ix_auth_sessions_parent ON twiggy.auth_sessions (parent_session_id);
        CREATE INDEX ix_auth_sessions_user_active ON twiggy.auth_sessions (user_id, revoked_at, expires_at);
        CREATE TABLE twiggy.conversations (
            id UUID NOT NULL PRIMARY KEY, user_id UUID NOT NULL, graph_checkpoint JSON NOT NULL,
            version INTEGER NOT NULL, CONSTRAINT ck_conversations_version CHECK (version >= 1),
            FOREIGN KEY(user_id) REFERENCES twiggy.users (id) ON DELETE CASCADE
        );
        CREATE TABLE twiggy.mutation_receipts (
            user_id UUID NOT NULL, operation VARCHAR(64) NOT NULL, request_id VARCHAR(128) NOT NULL,
            input_digest VARCHAR(64) NOT NULL, result_reference VARCHAR(128) NOT NULL,
            expires_at TIMESTAMP WITH TIME ZONE, PRIMARY KEY (user_id, operation, request_id),
            FOREIGN KEY(user_id) REFERENCES twiggy.users (id) ON DELETE CASCADE
        );
        CREATE TABLE twiggy.action_challenges (
            nonce_digest VARCHAR(64) NOT NULL PRIMARY KEY, user_id UUID NOT NULL, cart_id UUID NOT NULL,
            cart_version INTEGER NOT NULL, purpose VARCHAR(32) NOT NULL, proposal JSON NOT NULL,
            expires_at TIMESTAMP WITH TIME ZONE NOT NULL, consumed_at TIMESTAMP WITH TIME ZONE,
            FOREIGN KEY(user_id) REFERENCES twiggy.users (id) ON DELETE CASCADE
        );
        CREATE TABLE twiggy.dish_allergens (
            dish_id VARCHAR(5) NOT NULL, slug VARCHAR(64) NOT NULL, PRIMARY KEY (dish_id, slug),
            FOREIGN KEY(dish_id) REFERENCES twiggy.dishes (id) ON DELETE CASCADE,
            FOREIGN KEY(slug) REFERENCES twiggy.allergens (slug) ON DELETE RESTRICT
        );
        CREATE INDEX ix_dish_allergens_slug_dish ON twiggy.dish_allergens (slug, dish_id);
        CREATE TABLE twiggy.carts (
            id UUID NOT NULL PRIMARY KEY, user_id UUID NOT NULL, version INTEGER DEFAULT 1 NOT NULL,
            restaurant_id VARCHAR(4), address_id UUID, active_constraints JSON NOT NULL,
            default_override_limit INTEGER, created_at TIMESTAMP WITH TIME ZONE NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE NOT NULL, CONSTRAINT uq_carts_owner_id UNIQUE (id, user_id),
            CONSTRAINT uq_carts_id_restaurant UNIQUE (id, restaurant_id),
            CONSTRAINT fk_carts_address_owner FOREIGN KEY(user_id, address_id)
                REFERENCES twiggy.addresses (user_id, id), CONSTRAINT ck_carts_version CHECK (version >= 1),
            CONSTRAINT ck_carts_override CHECK (default_override_limit is null or default_override_limit >= 0),
            UNIQUE (user_id), FOREIGN KEY(user_id) REFERENCES twiggy.users (id) ON DELETE CASCADE,
            FOREIGN KEY(restaurant_id) REFERENCES twiggy.restaurants (id)
        );
        CREATE TABLE twiggy.preference_memory (
            user_id UUID NOT NULL, dish_id VARCHAR(5) NOT NULL, last_delivered_at TIMESTAMP WITH TIME ZONE NOT NULL,
            delivered_quantity INTEGER NOT NULL, source_order_id UUID NOT NULL, PRIMARY KEY (user_id, dish_id),
            FOREIGN KEY(user_id) REFERENCES twiggy.users (id) ON DELETE CASCADE,
            FOREIGN KEY(dish_id) REFERENCES twiggy.dishes (id) ON DELETE RESTRICT
        );
        CREATE TABLE twiggy.turns (
            id UUID NOT NULL PRIMARY KEY, conversation_id UUID NOT NULL, sequence INTEGER NOT NULL,
            role VARCHAR(24) NOT NULL, sanitized_context JSON NOT NULL, created_at TIMESTAMP WITH TIME ZONE NOT NULL,
            CONSTRAINT uq_turns_sequence UNIQUE (conversation_id, sequence),
            CONSTRAINT ck_turns_sequence CHECK (sequence >= 1),
            FOREIGN KEY(conversation_id) REFERENCES twiggy.conversations (id) ON DELETE CASCADE
        );
        CREATE TABLE twiggy.cart_items (
            cart_id UUID NOT NULL, restaurant_id VARCHAR(4) NOT NULL, dish_id VARCHAR(5) NOT NULL,
            quantity INTEGER NOT NULL, PRIMARY KEY (cart_id, dish_id),
            FOREIGN KEY(cart_id) REFERENCES twiggy.carts (id) ON DELETE CASCADE,
            FOREIGN KEY(dish_id) REFERENCES twiggy.dishes (id) ON DELETE RESTRICT,
            CONSTRAINT fk_cart_items_cart_restaurant FOREIGN KEY(cart_id, restaurant_id)
                REFERENCES twiggy.carts (id, restaurant_id),
            CONSTRAINT fk_cart_items_dish_restaurant FOREIGN KEY(restaurant_id, dish_id)
                REFERENCES twiggy.dishes (restaurant_id, id),
            CONSTRAINT ck_cart_items_quantity CHECK (quantity between 1 and 99)
        );
        CREATE TABLE twiggy.confirmations (
            id_digest VARCHAR(64) NOT NULL PRIMARY KEY, user_id UUID NOT NULL, cart_id UUID NOT NULL,
            cart_version INTEGER NOT NULL, profile_version INTEGER NOT NULL, address_id UUID NOT NULL,
            address_version INTEGER NOT NULL, summary JSON NOT NULL, channel VARCHAR(16) NOT NULL,
            session_binding VARCHAR(64), high_ack_digest VARCHAR(64), created_at TIMESTAMP WITH TIME ZONE NOT NULL,
            expires_at TIMESTAMP WITH TIME ZONE NOT NULL, consumed_at TIMESTAMP WITH TIME ZONE,
            revoked_at TIMESTAMP WITH TIME ZONE, CONSTRAINT uq_confirmations_owner_digest UNIQUE (user_id, id_digest),
            FOREIGN KEY(cart_id, user_id) REFERENCES twiggy.carts (id, user_id),
            CONSTRAINT fk_confirmations_address_owner FOREIGN KEY(user_id, address_id)
                REFERENCES twiggy.addresses (user_id, id),
            CONSTRAINT ck_confirmations_expiry CHECK (expires_at > created_at)
        );
        CREATE INDEX ix_confirmations_cart_version ON twiggy.confirmations (cart_id, cart_version);
        CREATE TABLE twiggy.orders (
            id UUID NOT NULL PRIMARY KEY, user_id UUID NOT NULL, confirmation_digest VARCHAR(64) NOT NULL,
            restaurant_id VARCHAR(4) NOT NULL, address_snapshot JSON NOT NULL, total INTEGER NOT NULL,
            eta_minutes INTEGER NOT NULL, state VARCHAR(24) NOT NULL, state_version INTEGER NOT NULL,
            next_transition_at TIMESTAMP WITH TIME ZONE, placed_at TIMESTAMP WITH TIME ZONE NOT NULL,
            CONSTRAINT uq_orders_confirmation UNIQUE (user_id, confirmation_digest),
            CONSTRAINT uq_orders_owner_id UNIQUE (id, user_id),
            CONSTRAINT fk_orders_confirmation_owner FOREIGN KEY(user_id, confirmation_digest)
                REFERENCES twiggy.confirmations (user_id, id_digest),
            CONSTRAINT ck_orders_state CHECK (state in ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')),
            FOREIGN KEY(restaurant_id) REFERENCES twiggy.restaurants (id) ON DELETE RESTRICT,
            FOREIGN KEY(user_id) REFERENCES twiggy.users (id) ON DELETE CASCADE
        );
        CREATE TABLE twiggy.order_items (
            order_id UUID NOT NULL, dish_id VARCHAR(5) NOT NULL, snapshot_name VARCHAR(160) NOT NULL,
            veg_type VARCHAR(16) NOT NULL, jain_friendly BOOLEAN NOT NULL, allergens JSON NOT NULL,
            spice_level INTEGER NOT NULL, unit_price INTEGER NOT NULL, quantity INTEGER NOT NULL,
            PRIMARY KEY (order_id, dish_id), FOREIGN KEY(order_id) REFERENCES twiggy.orders (id) ON DELETE CASCADE,
            FOREIGN KEY(dish_id) REFERENCES twiggy.dishes (id) ON DELETE RESTRICT,
            CONSTRAINT ck_order_items_quantity CHECK (quantity > 0),
            CONSTRAINT ck_order_items_unit_price CHECK (unit_price >= 0)
        );
        CREATE TABLE twiggy.status_events (
            order_id UUID NOT NULL, seq INTEGER NOT NULL, status VARCHAR(24) NOT NULL,
            occurred_at TIMESTAMP WITH TIME ZONE NOT NULL, PRIMARY KEY (order_id, seq),
            CONSTRAINT ck_status_events_status CHECK (status in ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')),
            CONSTRAINT ck_status_events_seq CHECK (seq >= 1),
            FOREIGN KEY(order_id) REFERENCES twiggy.orders (id) ON DELETE CASCADE
        );
        ALTER TABLE twiggy.profiles ADD CONSTRAINT fk_profiles_active_address_owner
            FOREIGN KEY(user_id, active_address_id) REFERENCES twiggy.addresses (user_id, id);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS twiggy.status_events;
        DROP TABLE IF EXISTS twiggy.order_items;
        DROP TABLE IF EXISTS twiggy.orders;
        DROP TABLE IF EXISTS twiggy.confirmations;
        DROP TABLE IF EXISTS twiggy.cart_items;
        DROP TABLE IF EXISTS twiggy.turns;
        DROP TABLE IF EXISTS twiggy.preference_memory;
        DROP TABLE IF EXISTS twiggy.carts;
        DROP TABLE IF EXISTS twiggy.dish_allergens;
        DROP TABLE IF EXISTS twiggy.action_challenges;
        DROP TABLE IF EXISTS twiggy.mutation_receipts;
        DROP TABLE IF EXISTS twiggy.conversations;
        DROP TABLE IF EXISTS twiggy.auth_sessions;
        DROP TABLE IF EXISTS twiggy.dishes;
        DROP TABLE IF EXISTS twiggy.profiles;
        DROP TABLE IF EXISTS twiggy.profile_allergens;
        DROP TABLE IF EXISTS twiggy.addresses;
        DROP TABLE IF EXISTS twiggy.rate_limit_buckets;
        DROP TABLE IF EXISTS twiggy.restaurants;
        DROP TABLE IF EXISTS twiggy.allergens;
        DROP TABLE IF EXISTS twiggy.users;
        """
    )
