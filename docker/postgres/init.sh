#!/bin/sh
# Runs ONCE, when the postgres volume is empty (official image: /docker-entrypoint-initdb.d).
# Creates one user and one database per service, like the native setup that check_db.py checks:
#   ff_identity -> ff_identity_db     ff_knowledge -> ff_knowledge_db
#   ff_chat     -> ff_chat_db         ff_support   -> ff_support_db
#   ff_audit    -> ff_audit_db (empty; the Audit service is not built yet)
#   ff_p2p      -> ff_p2p_db
# An OLD volume (made before P2P) never runs this file again: scripts\setup_p2p.ps1 -Target docker
# adds ff_p2p / ff_p2p_db there (idempotent).
# Human Support still connects as ff_chat for now (same as setup_human_support.ps1), so ff_chat
# may also create tables in ff_support_db.
# Passwords come from environment variables (root .env) through psql variables, never from this file.
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
    -v identity_pw="$IDENTITY_DB_PASSWORD" \
    -v knowledge_pw="$KNOWLEDGE_DB_PASSWORD" \
    -v chat_pw="$CHAT_DB_PASSWORD" \
    -v support_pw="$SUPPORT_DB_PASSWORD" \
    -v audit_pw="$AUDIT_DB_PASSWORD" \
    -v p2p_pw="$P2P_DB_PASSWORD" <<'SQL'
CREATE ROLE ff_identity  LOGIN PASSWORD :'identity_pw';
CREATE ROLE ff_knowledge LOGIN PASSWORD :'knowledge_pw';
CREATE ROLE ff_chat      LOGIN PASSWORD :'chat_pw';
CREATE ROLE ff_support   LOGIN PASSWORD :'support_pw';
CREATE ROLE ff_audit     LOGIN PASSWORD :'audit_pw';
CREATE ROLE ff_p2p       LOGIN PASSWORD :'p2p_pw';

CREATE DATABASE ff_identity_db  OWNER ff_identity;
CREATE DATABASE ff_knowledge_db OWNER ff_knowledge;
CREATE DATABASE ff_chat_db      OWNER ff_chat;
CREATE DATABASE ff_support_db   OWNER ff_support;
CREATE DATABASE ff_audit_db     OWNER ff_audit;
CREATE DATABASE ff_p2p_db       OWNER ff_p2p;

-- No service may open another service's database (design rule 1).
REVOKE CONNECT ON DATABASE ff_identity_db, ff_knowledge_db, ff_chat_db, ff_support_db, ff_audit_db, ff_p2p_db FROM PUBLIC;
GRANT CONNECT ON DATABASE ff_identity_db  TO ff_identity;
GRANT CONNECT ON DATABASE ff_knowledge_db TO ff_knowledge;
GRANT CONNECT ON DATABASE ff_chat_db      TO ff_chat;
GRANT CONNECT ON DATABASE ff_support_db   TO ff_support, ff_chat;
GRANT CONNECT ON DATABASE ff_audit_db     TO ff_audit;
GRANT CONNECT ON DATABASE ff_p2p_db       TO ff_p2p;
GRANT CREATE, TEMPORARY ON DATABASE ff_support_db TO ff_chat;

-- pgvector needs a superuser to install; the migrations then find it already there.
\connect ff_knowledge_db
CREATE EXTENSION IF NOT EXISTS vector;
\connect ff_chat_db
CREATE EXTENSION IF NOT EXISTS vector;

-- Human Support runs as ff_chat for now (hardening item 9 moves it to ff_support).
\connect ff_support_db
GRANT ALL ON SCHEMA public TO ff_chat;
SQL

echo "init.sh: FinanceFlow users and databases created"
