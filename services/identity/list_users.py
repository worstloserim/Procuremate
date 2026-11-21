import asyncio
from sqlalchemy import text
from app.db import engine

async def main():
    async with engine.connect() as c:
        rows = await c.execute(text(
            "SELECT u.email, r.* FROM users u "
            "JOIN user_roles ur ON ur.user_id = u.id "
            "JOIN roles r ON r.id = ur.role_id"))
        for row in rows:
            print(tuple(row))
    await engine.dispose()

asyncio.run(main())
