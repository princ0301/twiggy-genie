-- Least-privilege role template. Run only as the reviewed database owner in a
-- disposable or approved environment. Never run this file against Supabase
-- without explicit authorization. Replace placeholders out of band.

CREATE SCHEMA IF NOT EXISTS twiggy;

CREATE ROLE twiggy_owner NOLOGIN;
CREATE ROLE twiggy_migrator LOGIN PASSWORD :'migration_password';
CREATE ROLE twiggy_runtime LOGIN PASSWORD :'runtime_password';
CREATE ROLE twiggy_worker LOGIN PASSWORD :'worker_password';
CREATE ROLE twiggy_seed LOGIN PASSWORD :'seed_password';
CREATE ROLE twiggy_retention LOGIN PASSWORD :'retention_password';

ALTER SCHEMA twiggy OWNER TO twiggy_owner;
REVOKE ALL ON SCHEMA twiggy FROM PUBLIC;

ALTER ROLE twiggy_migrator NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
ALTER ROLE twiggy_runtime NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
ALTER ROLE twiggy_worker NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
ALTER ROLE twiggy_seed NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
ALTER ROLE twiggy_retention NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;

GRANT USAGE ON SCHEMA twiggy TO twiggy_runtime, twiggy_worker, twiggy_seed, twiggy_retention;
GRANT USAGE, CREATE ON SCHEMA twiggy TO twiggy_migrator;
GRANT twiggy_owner TO twiggy_migrator;

-- Runtime: catalogue is strictly read-only; user/profile/cart tables receive
-- only the DML needed by the shared backend service layer.
GRANT SELECT ON twiggy.restaurants, twiggy.dishes, twiggy.allergens, twiggy.dish_allergens TO twiggy_runtime;
REVOKE INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON twiggy.restaurants, twiggy.dishes, twiggy.allergens, twiggy.dish_allergens FROM twiggy_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE ON twiggy.users, twiggy.profiles, twiggy.profile_allergens,
    twiggy.addresses, twiggy.carts, twiggy.cart_items, twiggy.auth_sessions,
    twiggy.confirmations, twiggy.orders, twiggy.order_items, twiggy.status_events,
    twiggy.conversations, twiggy.turns, twiggy.mutation_receipts, twiggy.action_challenges,
    twiggy.preference_memory, twiggy.rate_limit_buckets, twiggy.approval_actions,
    twiggy.genie_approvals TO twiggy_runtime;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA twiggy TO twiggy_runtime;
-- Worker can update lifecycle tables but cannot alter schema.
GRANT SELECT, INSERT, UPDATE, DELETE ON twiggy.orders, twiggy.order_items, twiggy.status_events TO twiggy_worker;
GRANT SELECT, UPDATE ON twiggy.carts, twiggy.cart_items TO twiggy_worker;
GRANT SELECT, INSERT, UPDATE ON twiggy.preference_memory TO twiggy_worker;
-- Seed owns catalogue writes only.
GRANT SELECT, INSERT, UPDATE, DELETE ON twiggy.restaurants, twiggy.dishes, twiggy.allergens, twiggy.dish_allergens TO twiggy_seed;
-- Retention can delete expired user trees, but cannot alter tables or catalogue.
GRANT SELECT, DELETE ON twiggy.users, twiggy.profiles, twiggy.profile_allergens, twiggy.addresses,
    twiggy.carts, twiggy.cart_items, twiggy.auth_sessions, twiggy.confirmations,
    twiggy.conversations, twiggy.turns, twiggy.mutation_receipts, twiggy.action_challenges TO twiggy_retention;
GRANT SELECT, DELETE ON twiggy.approval_actions TO twiggy_retention;

ALTER DEFAULT PRIVILEGES FOR ROLE twiggy_owner IN SCHEMA twiggy REVOKE ALL ON TABLES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE twiggy_owner IN SCHEMA twiggy REVOKE INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON TABLES FROM twiggy_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE twiggy_owner IN SCHEMA twiggy GRANT SELECT ON TABLES TO twiggy_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE twiggy_owner IN SCHEMA twiggy GRANT USAGE, SELECT ON SEQUENCES TO twiggy_runtime;

-- Verification examples (run separately, never as part of application startup):
-- SET ROLE twiggy_runtime; CREATE TABLE twiggy.must_fail(id integer); RESET ROLE;
-- SET ROLE twiggy_runtime; SELECT count(*) FROM twiggy.restaurants; RESET ROLE;
-- No anon/authenticated/Data API grants are included.
