import psycopg

DBS = {
    "ff_identity_db": "ff_identity",
    "ff_knowledge_db": "ff_knowledge",
    "ff_chat_db": "ff_chat",
    "ff_support_db": "ff_support",
    "ff_audit_db": "ff_audit",
}

for db, user in DBS.items():
    with psycopg.connect(
        host="localhost", port=5432, dbname=db, user=user, password="admin"
    ) as conn:
        version = conn.execute("select version()").fetchone()[0]
        print(f"OK  {db} as {user}: {version[:30]}")