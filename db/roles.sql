-- Run manually as the Supabase project owner in a reviewed environment.
-- Passwords and project-specific role names are supplied out of band.
CREATE SCHEMA IF NOT EXISTS twiggy;

CREATE ROLE twiggy_owner NOLOGIN;
CREATE ROLE twiggy_migrator NOLOGIN;
CREATE ROLE twiggy_runtime LOGIN PASSWORD '<runtime-password>';
CREATE ROLE twiggy_worker LOGIN PASSWORD '<worker-password>';
CREATE ROLE twiggy_seed LOGIN PASSWORD '<seed-password>';
CREATE ROLE twiggy_retention LOGIN PASSWORD '<retention-password>';

REVOKE ALL ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON SCHEMA twiggy FROM PUBLIC;
GRANT USAGE ON SCHEMA twiggy TO twiggy_runtime, twiggy_worker, twiggy_seed, twiggy_retention;
GRANT twiggy_owner TO twiggy_migrator;
ALTER ROLE twiggy_runtime NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
ALTER ROLE twiggy_worker NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
ALTER ROLE twiggy_seed NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
ALTER ROLE twiggy_retention NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;

-- The migration role alone may assume the schema owner. Replace table grants
-- with the exact generated migration grants after the first reviewed revision.
GRANT USAGE ON SCHEMA twiggy TO twiggy_migrator;
-- The Supabase Data API is disabled for this project. Do not grant anon or
-- authenticated access to twiggy tables.
