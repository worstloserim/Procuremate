Human Support service: port 8004. API docs: http://127.0.0.1:8004/docs
Needs: Identity on 8001, ff_support_db, DATABASE_URL in services\human_support\.env,
INTERNAL_SERVICE_KEY in the root .env (the same value is read by Chat).
