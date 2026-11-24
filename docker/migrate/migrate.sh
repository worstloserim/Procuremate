#!/bin/sh
# Runs the Alembic migrations of every service, one after the other.
# Each service gets its own DATABASE_URL (set in docker-compose.yml from the root .env passwords).
# Stops at the first error, so the services never start on a half-migrated database.
set -eu

migrate() {
    service="$1"
    url="$2"
    echo "migrate: $service ..."
    cd "/app/services/$service"
    DATABASE_URL="$url" alembic upgrade head
    echo "migrate: $service done"
}

migrate identity      "$IDENTITY_DATABASE_URL"
migrate knowledge     "$KNOWLEDGE_DATABASE_URL"
migrate chat          "$CHAT_DATABASE_URL"
migrate human_support "$SUPPORT_DATABASE_URL"
migrate p2p           "$P2P_DATABASE_URL"

echo "migrate: all services are at head"
