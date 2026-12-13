#!/bin/bash
# Runs once, when the container's database is first created. Same roles as db/setup.sql.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<-EOSQL
	CREATE ROLE oracle LOGIN PASSWORD '${DB_PASSWORD}';
	CREATE ROLE oracle_ro LOGIN PASSWORD '${DB_RO_PASSWORD}';
	CREATE DATABASE oracle OWNER oracle;
EOSQL

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname oracle <<-EOSQL
	CREATE EXTENSION IF NOT EXISTS vector;
	GRANT CONNECT ON DATABASE oracle TO oracle_ro;
	GRANT USAGE ON SCHEMA public TO oracle_ro;
	ALTER DEFAULT PRIVILEGES FOR ROLE oracle IN SCHEMA public GRANT SELECT ON TABLES TO oracle_ro;
EOSQL
