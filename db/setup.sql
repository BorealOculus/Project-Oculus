-- One-time setup, run as the postgres superuser via scripts/setup_db.ps1.
-- Re-running is safe: it re-syncs the role passwords with .env.
\set ON_ERROR_STOP on

SELECT 'CREATE ROLE oracle LOGIN'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'oracle') \gexec
SELECT format('ALTER ROLE oracle PASSWORD %L', :'oracle_pw') \gexec

SELECT 'CREATE ROLE oracle_ro LOGIN'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'oracle_ro') \gexec
SELECT format('ALTER ROLE oracle_ro PASSWORD %L', :'oracle_ro_pw') \gexec

SELECT 'CREATE DATABASE oracle OWNER oracle'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'oracle') \gexec

\connect oracle

-- pgvector (needs superuser, so it lives here rather than in schema.sql)
CREATE EXTENSION IF NOT EXISTS vector;

GRANT CONNECT ON DATABASE oracle TO oracle_ro;
GRANT USAGE ON SCHEMA public TO oracle_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO oracle_ro;
-- Tables the bot creates later (as oracle) are readable by oracle_ro automatically.
ALTER DEFAULT PRIVILEGES FOR ROLE oracle IN SCHEMA public GRANT SELECT ON TABLES TO oracle_ro;
