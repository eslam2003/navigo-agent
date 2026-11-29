#!/bin/sh
# Least-privilege application role. Runs on first init (docker-entrypoint-initdb.d) and is
# idempotent, so it can be re-run on an existing volume to rotate passwords:
#   docker compose exec -T postgres sh /docker-entrypoint-initdb.d/10-app-role.sh
# Passwords come from the container env (POSTGRES_PASSWORD, NAVIGO_APP_PASSWORD), never argv.
set -eu
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
  -v app_pw="$NAVIGO_APP_PASSWORD" -v owner_pw="$POSTGRES_PASSWORD" -v db="$POSTGRES_DB" <<'SQL'
SELECT format('CREATE ROLE navigo_app LOGIN PASSWORD %L', :'app_pw')
  WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'navigo_app') \gexec
SELECT format('ALTER ROLE navigo_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD %L',
              :'app_pw') \gexec
SELECT format('ALTER ROLE %I PASSWORD %L', current_user, :'owner_pw') \gexec
REVOKE ALL ON DATABASE :"db" FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE :"db" TO navigo_app;
GRANT USAGE ON SCHEMA public TO navigo_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO navigo_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO navigo_app;
ALTER DEFAULT PRIVILEGES FOR ROLE CURRENT_USER IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO navigo_app;
ALTER DEFAULT PRIVILEGES FOR ROLE CURRENT_USER IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO navigo_app;
SQL
echo "navigo_app role ready (DML only, no DDL)"
