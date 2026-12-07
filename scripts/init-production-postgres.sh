#!/bin/sh
set -eu

: "${WEBNEXUS_DB_NAME:?Application database name is required}"
: "${WEBNEXUS_DB_USER:?Application database user is required}"
: "${WEBNEXUS_DB_PASSWORD:?Application database password is required}"

psql --no-psqlrc --quiet --set ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<'SQL'
\getenv app_database WEBNEXUS_DB_NAME
\getenv app_role WEBNEXUS_DB_USER
\getenv app_password WEBNEXUS_DB_PASSWORD
CREATE ROLE :"app_role" LOGIN PASSWORD :'app_password';
CREATE DATABASE :"app_database" OWNER :"app_role";
REVOKE CONNECT ON DATABASE :"app_database" FROM PUBLIC;
SQL
