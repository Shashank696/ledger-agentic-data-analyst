-- Run this script once as a database admin on PostgreSQL (Supabase or Neon)
-- to create the dedicated write and read-only roles.

-- 1. Dedicated Write Role (for /upload & metadata tables only)
CREATE ROLE analyst_ingest WITH LOGIN PASSWORD 'CHANGE_ME_STRONG_INGEST_PASSWORD';
GRANT CONNECT ON DATABASE postgres TO analyst_ingest;
GRANT USAGE, CREATE ON SCHEMA public TO analyst_ingest;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO analyst_ingest;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO analyst_ingest;

-- 2. Dedicated Read-Only Role (for the AI Agent SQL Tool ONLY)
CREATE ROLE analyst_readonly WITH LOGIN PASSWORD 'CHANGE_ME_STRONG_READONLY_PASSWORD';
GRANT CONNECT ON DATABASE postgres TO analyst_readonly;
GRANT USAGE ON SCHEMA public TO analyst_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO analyst_readonly;

-- Ensure future dataset_<uuid> tables created by analyst_ingest are readable
-- by analyst_readonly (and explicitly revoke metadata access if desired).
ALTER DEFAULT PRIVILEGES FOR ROLE analyst_ingest IN SCHEMA public
    GRANT SELECT ON TABLES TO analyst_readonly;

-- Recommended: deny read-only role access to chat history & internal metadata
REVOKE ALL ON TABLE datasets, chat_sessions, chat_messages FROM analyst_readonly;

-- Hard safety timeout for the read-only role
ALTER ROLE analyst_readonly SET statement_timeout = '5s';
ALTER ROLE analyst_readonly SET default_transaction_read_only = on;
